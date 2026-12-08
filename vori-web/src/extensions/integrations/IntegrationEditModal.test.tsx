/**
 * The Integrations create/edit form (B3, `integrationsdoor`), driven
 * without a backend: `connection.act` is mocked so what the form would put
 * on the wire is inspectable, which is the whole question here.
 *
 * Two claims are worth a test and the rest is rendering:
 *
 * 1. **The payload declares credential SLOTS and carries no value.** The
 *    server refuses one under every spelling — that is proven in
 *    `scripts/test_extensions_integration_doors.py`, against the real
 *    socket — but the form should never be the thing that sends one, and
 *    a value field quietly appearing on it later is exactly the kind of
 *    regression nobody notices. So this asserts on the serialised act
 *    payload, not on the DOM.
 * 2. **The kind decides the rest of the form**, and it is locked on an
 *    edit, because `update_integration` refuses a change of it.
 */
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { renderWithProviders as render } from '../../testUtils';
import { queryClient } from '../../connection/query';
import { useLive } from '../../store/live';
import { useWiredStore } from '../../store/wired';

const mockAct = vi.fn();

vi.mock('../../connection/connection', () => ({
  connection: {
    act: (...args: unknown[]) => mockAct(...args),
    query: vi.fn(),
  },
}));

const { IntegrationEditModal } = await import('./IntegrationEditModal');

/** the payload of the one `integration_verb` call the form made */
function sent(): Record<string, unknown> {
  expect(mockAct).toHaveBeenCalledTimes(1);
  const [act, params] = mockAct.mock.calls[0] as [string, Record<string, unknown>];
  expect(act).toBe('integration_verb');
  return params;
}

beforeEach(() => {
  queryClient.clear();
  useLive.getState().setConn('live');
  useWiredStore.getState().setFromHello({}, ['integration_verb'], [], undefined, []);
  mockAct.mockReset().mockImplementation(
    (_act: string, _p: unknown, cb: (ok: boolean, why: string, data: unknown) => void) =>
      cb(true, '', { item: { slug: 'dev-account' } }),
  );
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe('IntegrationEditModal', () => {
  test('a command integration is created with credential SLOTS and no value', async () => {
    render(<IntegrationEditModal slug={null} open onClose={() => {}} />);

    fireEvent.change(screen.getByPlaceholderText('Linear'), {
      target: { value: 'Dev account' },
    });
    fireEvent.click(screen.getByRole('radio', { name: /command/ }));
    fireEvent.change(screen.getByPlaceholderText('cloudtool whoami'), {
      target: { value: 'cloudtool whoami' },
    });

    fireEvent.click(screen.getByText('+ credential slot'));
    fireEvent.change(screen.getByLabelText('credential key 1'), {
      target: { value: 'token' },
    });
    fireEvent.change(screen.getByLabelText('credential env var 1'), {
      target: { value: 'CLOUD_TOKEN' },
    });

    fireEvent.click(screen.getByText('Create'));
    await waitFor(() => expect(mockAct).toHaveBeenCalled());

    const params = sent();
    expect(params.action).toBe('create');
    const fields = params.fields as Record<string, unknown>;
    expect(fields.integration_kind).toBe('command');
    expect(fields.probe).toEqual({ run: 'cloudtool whoami' });
    expect(fields.secrets).toEqual([
      { key: 'token', env_var: 'CLOUD_TOKEN', required: true, hint: '' },
    ]);

    // The claim, stated against the bytes: nothing anywhere in what this
    // form sends is a place a credential could sit.
    const blob = JSON.stringify(params);
    for (const word of ['"value"', '"secret"', '"token":"', '"credential"',
      '"password"', '"arg"']) {
      expect(blob).not.toContain(word);
    }
  });

  test('there is no value input on the form at all', () => {
    render(<IntegrationEditModal slug={null} open onClose={() => {}} />);
    fireEvent.click(screen.getByText('+ credential slot'));
    expect(document.querySelectorAll('input[type="password"]')).toHaveLength(0);
    expect(screen.queryByLabelText(/credential value/i)).toBeNull();
  });

  test('an mcp integration sends the mcp block and no probe', async () => {
    render(<IntegrationEditModal slug={null} open onClose={() => {}} />);
    fireEvent.change(screen.getByPlaceholderText('Linear'), {
      target: { value: 'Playwright' },
    });
    fireEvent.change(screen.getByPlaceholderText('npx'), {
      target: { value: 'npx' },
    });
    fireEvent.change(screen.getByPlaceholderText('-y @acme/mcp-server'), {
      target: { value: '-y @playwright/mcp@latest' },
    });
    fireEvent.click(screen.getByText('Create'));
    await waitFor(() => expect(mockAct).toHaveBeenCalled());

    const fields = sent().fields as Record<string, unknown>;
    expect(fields.integration_kind).toBe('mcp');
    expect(fields.mcp).toEqual({
      transport: 'stdio', scope: 'user', command: 'npx',
      args: ['-y', '@playwright/mcp@latest'],
    });
    // an mcp probe and repair are implicit; a hand-written one is refused
    // at validation, so the form must not offer or send them
    expect(fields.probe).toBeUndefined();
    expect(fields.repair).toBeUndefined();
  });

  test('a repair that needs a person cannot also run unattended', async () => {
    render(<IntegrationEditModal slug={null} open onClose={() => {}} />);
    fireEvent.change(screen.getByPlaceholderText('Linear'), { target: { value: 'Dev' } });
    fireEvent.click(screen.getByRole('radio', { name: /command/ }));
    fireEvent.click(screen.getByRole('checkbox', { name: /may run unattended/ }));
    fireEvent.click(screen.getByRole('checkbox', { name: /needs a person/ }));

    expect(screen.getByRole('checkbox', { name: /may run unattended/ })).toBeDisabled();
    fireEvent.click(screen.getByText('Create'));
    await waitFor(() => expect(mockAct).toHaveBeenCalled());
    const fields = sent().fields as Record<string, unknown>;
    expect(fields.repair).toMatchObject({ interactive: true, unattended: false });
  });

  test('an edit whose definition has not been read cannot save a blank patch', async () => {
    // `ext.read` is not served here, so the query never resolves. The form
    // must not fall back to an empty draft: saving that would send a patch
    // blanking every field of a definition someone opened to rename.
    render(<IntegrationEditModal slug="dev-account" open onClose={() => {}} />);
    expect(screen.getByText(/reading the definition/)).toBeTruthy();
    expect(screen.queryByPlaceholderText('Linear')).toBeNull();
    expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    expect(mockAct).not.toHaveBeenCalled();
  });

  test('a refusal is shown verbatim and nothing closes', async () => {
    mockAct.mockImplementation(
      (_a: string, _p: unknown, cb: (ok: boolean, why: string) => void) =>
        cb(false, 'probe.run: required — a command integration is the command that '
          + "answers 'am I still signed in?'"),
    );
    const onClose = vi.fn();
    render(<IntegrationEditModal slug={null} open onClose={onClose} />);
    fireEvent.change(screen.getByPlaceholderText('Linear'), { target: { value: 'Dev' } });
    fireEvent.click(screen.getByRole('radio', { name: /command/ }));
    fireEvent.click(screen.getByText('Create'));

    await screen.findByRole('alert');
    expect(screen.getByRole('alert').textContent).toContain('probe.run: required');
    expect(onClose).not.toHaveBeenCalled();
  });
});
