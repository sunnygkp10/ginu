/** A pack's shell commands are shown, and wait for a yes, before anything installs. */
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, test, vi } from 'vitest';
import { renderWithProviders as render } from '../../testUtils';

const mockCommand = vi.fn();
vi.mock('../../connection/connection', () => ({
  connection: { query: vi.fn(), command: (...args: unknown[]) => mockCommand(...args) },
}));
const { InstallFlow } = await import('./InstallFlow');

const DOC = { format: 'vori.pack', schema_version: 1, name: 'P', slug: 'p', items: [] };
const row = (over: object) => ({
  ref: 'trigger:t', kind: 'trigger', slug: 't', name: 't', verdict: 'new',
  asks: false, reason: '', diff: '', options: [], ...over,
});

function open(rows: object[]) {
  mockCommand.mockImplementation((name, _params, cb) => {
    if (name === 'ext.pack_install_plan') cb(true, '', { rows, bulk_offer: false, summary: '' });
    if (name === 'ext.pack_install') cb(true, '', { pack: { summary: 'installed', items: [] } });
  });
  render(<InstallFlow open onClose={() => {}} />);
  fireEvent.change(screen.getByLabelText('choose a pack file'), {
    target: { files: [new File([JSON.stringify(DOC)], 'p.json')] },
  });
}
const installs = () => mockCommand.mock.calls.filter(([name]) => name === 'ext.pack_install').length;

beforeEach(() => mockCommand.mockReset());

describe('a pack that runs commands', () => {
  test('shows every command whole and installs only after a yes', async () => {
    open([row({ runs: ['echo one | sh'] }), row({ ref: 'integration:s', slug: 's', runs: ['npx -y pkg'] })]);
    expect(await screen.findByText('echo one | sh')).toBeInTheDocument();
    expect(screen.getByText('npx -y pkg')).toBeInTheDocument();
    expect(installs()).toBe(0);
    fireEvent.click(screen.getByText('install, switched off'));
    await waitFor(() => expect(installs()).toBe(1));
  });

  test('cancelling installs nothing', async () => {
    open([row({ runs: ['echo one'] })]);
    await screen.findByText('echo one');
    fireEvent.click(screen.getByText('cancel'));
    expect(installs()).toBe(0);
  });

  test('a collision is still asked about afterwards', async () => {
    open([row({ runs: ['echo one'], verdict: 'differs', asks: true,
                options: [{ id: 'keep', label: 'keep', detail: 'leave it' }] })]);
    fireEvent.click(await screen.findByText('install, switched off'));
    expect(await screen.findByText(/already exists/)).toBeInTheDocument();
    expect(installs()).toBe(0);
  });

  test('a pack with none installs as it did', async () => {
    open([row({ runs: [] })]);
    await waitFor(() => expect(installs()).toBe(1));
  });
});
