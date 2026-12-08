/**
 * The export picker (packsui, task 32), driven without a backend: the
 * wired-registry and live-connection stores are set directly (the pattern
 * this codebase already uses to prove a screen composes over fixture data —
 * `ExtensionList.test.tsx`), and `connection.query`/`connection.command`
 * are mocked so `useServerQuery` and the export button have something to
 * call into that isn't a socket.
 */
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { renderWithProviders as render } from '../../testUtils';
import { queryClient } from '../../connection/query';
import { useLive } from '../../store/live';
import { useWiredStore } from '../../store/wired';
import type { ExportPickerGroup } from './types';

const mockQuery = vi.fn();
const mockCommand = vi.fn();

vi.mock('../../connection/connection', () => ({
  connection: {
    query: (...args: unknown[]) => mockQuery(...args),
    command: (...args: unknown[]) => mockCommand(...args),
  },
}));

const { ExportPicker } = await import('./ExportPicker');

const GROUPS: ExportPickerGroup[] = [
  {
    kind: 'agent',
    items: [
      { kind: 'agent', slug: 'clean', name: 'clean', checked: true, bytes: 512, secret_reason: '' },
      {
        kind: 'agent', slug: 'leaky', name: 'leaky', checked: false, bytes: 900,
        secret_reason: 'refusing to write what looks like a OpenAI/Anthropic-style key',
      },
    ],
  },
];

beforeEach(() => {
  queryClient.clear();
  useLive.getState().setConn('live');
  useWiredStore.getState().setFromHello({}, [], [], undefined, ['ext.pack_export_picker']);
  mockQuery.mockReset().mockResolvedValue({ groups: GROUPS });
  mockCommand.mockReset();
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe('ExportPicker', () => {
  test('a clean item is selectable; a secret-lint hit is struck and unselectable', async () => {
    render(<ExportPicker open onClose={() => {}} />);
    await screen.findByText('clean');

    const boxes = screen.getAllByRole('checkbox');
    // group-header checkbox + one per item
    expect(boxes.length).toBe(3);

    expect(screen.getByText(/refusing to write what looks like/)).toBeInTheDocument();
    const leakyRow = screen.getByText(/refusing to write what looks like/).closest('label');
    const leakyCheckbox = leakyRow?.querySelector('input[type="checkbox"]') as HTMLInputElement;
    expect(leakyCheckbox.disabled).toBe(true);
    expect(leakyCheckbox.checked).toBe(false);

    // footer starts with only the clean item counted
    expect(screen.getByText(/1 item\(s\) · 512 B/)).toBeInTheDocument();
  });

  test('export sends only the checked, non-struck selection', async () => {
    render(<ExportPicker open onClose={() => {}} />);
    await screen.findByText('clean');

    fireEvent.change(screen.getByPlaceholderText('pack name'), { target: { value: 'My Pack' } });
    mockCommand.mockImplementation((_name, _params, cb) => {
      cb(true, '', { doc: { slug: 'my-pack' }, struck: [] });
    });

    fireEvent.click(screen.getByRole('button', { name: 'export' }));

    await waitFor(() => expect(mockCommand).toHaveBeenCalled());
    const [name, params] = mockCommand.mock.calls[0];
    expect(name).toBe('ext.pack_export');
    expect(params).toMatchObject({ selection: [['agent', 'clean']], name: 'My Pack' });
  });
});
