/**
 * The install flow (packsui, task 32), driven without a backend:
 * `connection.command` is mocked per call name, and the bundle "on disk"
 * is a real in-memory `File` — the flow's own `file.text()` read is
 * exercised, not stubbed around.
 */
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, test, vi } from 'vitest';
import { renderWithProviders as render } from '../../testUtils';
import type { InstallPlan } from './types';

const mockCommand = vi.fn();

vi.mock('../../connection/connection', () => ({
  connection: {
    query: vi.fn(),
    command: (...args: unknown[]) => mockCommand(...args),
  },
}));

const { InstallFlow } = await import('./InstallFlow');

const DOC = { format: 'vori.pack', schema_version: 1, name: 'Two Collisions', slug: 'two', items: [] };

const TWO_ASK_PLAN: InstallPlan = {
  bulk_offer: true,
  summary: '2 differs',
  rows: [
    {
      ref: 'agent:alpha', kind: 'agent', slug: 'alpha', name: 'alpha', verdict: 'differs',
      asks: true, reason: '', diff: '',
      options: [
        { id: 'replace', label: 'replace', detail: 'overwrite your alpha' },
        { id: 'keep', label: 'keep mine', detail: 'leave alpha as it is' },
        { id: 'alongside', label: 'install alongside', detail: 'install as alpha (2)' },
      ],
    },
    {
      ref: 'agent:beta', kind: 'agent', slug: 'beta', name: 'beta', verdict: 'differs',
      asks: true, reason: '', diff: '',
      options: [
        { id: 'replace', label: 'replace', detail: 'overwrite your beta' },
        { id: 'keep', label: 'keep mine', detail: 'leave beta as it is' },
        { id: 'alongside', label: 'install alongside', detail: 'install as beta (2)' },
      ],
    },
  ],
};

function upload(input: HTMLInputElement, text: string) {
  const file = new File([text], 'two.vori.pack.json', { type: 'application/json' });
  fireEvent.change(input, { target: { files: [file] } });
}

beforeEach(() => {
  mockCommand.mockReset();
});

describe('InstallFlow', () => {
  test('a single collision asks once, with no bulk option, then installs', async () => {
    mockCommand.mockImplementation((name, _params, cb) => {
      if (name === 'ext.pack_install_plan') {
        cb(true, '', { ...TWO_ASK_PLAN, bulk_offer: false, rows: [TWO_ASK_PLAN.rows[0]] });
      } else if (name === 'ext.pack_install') {
        cb(true, '', { pack: { summary: '1 item replaced', items: [{ slug: 'alpha' }] } });
      }
    });

    render(<InstallFlow open onClose={() => {}} />);
    upload(screen.getByLabelText('choose a pack file'), JSON.stringify(DOC));

    await screen.findByText(/alpha \(agent\) already exists/);
    expect(screen.queryByText(/and do the same for the rest/)).not.toBeInTheDocument();

    fireEvent.click(screen.getByText('overwrite your alpha'));

    await waitFor(() => expect(mockCommand).toHaveBeenCalledWith(
      'ext.pack_install',
      { doc: DOC, resolutions: { 'agent:alpha': 'replace' } },
      expect.any(Function),
    ));
    await screen.findByText('1 item replaced');
  });

  test('arming the bulk option on the first collision answers every collision at once', async () => {
    mockCommand.mockImplementation((name, _params, cb) => {
      if (name === 'ext.pack_install_plan') {
        cb(true, '', TWO_ASK_PLAN);
      } else if (name === 'ext.pack_install') {
        cb(true, '', { pack: { summary: '2 items replaced', items: [{ slug: 'alpha' }, { slug: 'beta' }] } });
      }
    });

    render(<InstallFlow open onClose={() => {}} />);
    upload(screen.getByLabelText('choose a pack file'), JSON.stringify(DOC));

    await screen.findByText(/and do the same for the rest \(1 more\)/);
    // arm the bulk toggle — still the first question, nothing installed yet
    fireEvent.click(screen.getByText(/and do the same for the rest/));
    expect(mockCommand).not.toHaveBeenCalledWith('ext.pack_install', expect.anything(), expect.anything());

    fireEvent.click(screen.getByText('overwrite your alpha'));

    await waitFor(() => expect(mockCommand).toHaveBeenCalledWith(
      'ext.pack_install',
      { doc: DOC, resolutions: { '*': 'replace' } },
      expect.any(Function),
    ));
    await screen.findByText('2 items replaced');
  });

  test('declining the bulk option walks each collision in turn', async () => {
    mockCommand.mockImplementation((name, _params, cb) => {
      if (name === 'ext.pack_install_plan') {
        cb(true, '', TWO_ASK_PLAN);
      } else if (name === 'ext.pack_install') {
        cb(true, '', { pack: { summary: 'kept one, replaced one', items: [] } });
      }
    });

    render(<InstallFlow open onClose={() => {}} />);
    upload(screen.getByLabelText('choose a pack file'), JSON.stringify(DOC));

    await screen.findByText(/alpha \(agent\) already exists/);
    fireEvent.click(screen.getByText('leave alpha as it is'));

    await screen.findByText(/beta \(agent\) already exists/);
    fireEvent.click(screen.getByText('overwrite your beta'));

    await waitFor(() => expect(mockCommand).toHaveBeenCalledWith(
      'ext.pack_install',
      { doc: DOC, resolutions: { 'agent:alpha': 'keep', 'agent:beta': 'replace' } },
      expect.any(Function),
    ));
  });
});
