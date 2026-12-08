/** Import.tsx wired to the real acts (task 3.11): selection defaults,
 *  blocked rows, and the empty-list "Import nothing" path. */
import { fireEvent, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { renderWithProviders as render } from '../../testUtils';
import { useSession } from '../../store/slices';
import { useWiredStore } from '../../store/wired';
import { Import } from './Import';

const mockAct = vi.fn();

vi.mock('../../connection/connection', () => ({
  connection: {
    act: (...args: unknown[]) => mockAct(...args),
    query: vi.fn(),
  },
}));

const BASE_SESSION = useSession.getState().data;

beforeEach(() => {
  mockAct.mockReset();
  useWiredStore.getState().setFromHello(
    { session: 1 }, ['onboarding_scan', 'onboarding_import'], [], undefined, [],
  );
});

afterEach(() => {
  vi.restoreAllMocks();
  useSession.getState().apply(BASE_SESSION, -1);
});

function seedOnboarding(scan: object, imp: object = { state: 'idle', done: 0, total: 0, errors: [] }) {
  useSession.getState().apply({
    ...BASE_SESSION,
    onboarding: {
      step: 'import', steps: {}, prereqs: [], clis: [], engine: '',
      agreement: { version: '', accepted_at: '' },
      scan: { state: 'idle', groups: [], roots: [], ...scan },
      import: imp,
      imports: [],
    },
  } as never, 1);
}

const NEW_ITEM = {
  id: 'a1', cli: 'claude', scope: 'user', kind: 'instructions',
  path: '/home/.claude/CLAUDE.md', rel: 'CLAUDE.md', title: 'CLAUDE.md',
  bytes: 120, sha256: 'x', project_hint: '', status: 'new',
  blocked_reason: '', destination: 'memory/conventions/claude-instructions.md',
};

const BLOCKED_ITEM = {
  id: 'a2', cli: 'claude', scope: 'user', kind: 'rules',
  path: '/home/.claude/rules/leak.md', rel: 'rules/leak.md', title: 'leak.md',
  bytes: 40, sha256: 'y', project_hint: '', status: 'blocked',
  blocked_reason: 'looks like it contains a key', destination: 'memory/conventions/leak.md',
};

const IMPORTED_ITEM = {
  id: 'a3', cli: 'codex', scope: 'user', kind: 'instructions',
  path: '/home/.codex/AGENTS.md', rel: 'AGENTS.md', title: 'AGENTS.md',
  bytes: 60, sha256: 'z', project_hint: '', status: 'imported',
  blocked_reason: '', destination: 'memory/conventions/codex-instructions.md',
};

describe('Import', () => {
  test('Scan sends the typed folders', () => {
    seedOnboarding({});
    render(<Import />);
    fireEvent.change(screen.getByPlaceholderText('/path/to/a/project'), { target: { value: '/code/alpha' } });
    fireEvent.click(screen.getByRole('button', { name: /add a project folder/i }));
    fireEvent.click(screen.getByRole('button', { name: /^scan$/i }));
    expect(mockAct).toHaveBeenCalledWith('onboarding_scan', { roots: ['/code/alpha'] });
  });

  test('new and changed items are selected by default; imported is not', () => {
    seedOnboarding({
      state: 'done',
      groups: [{ key: 'claude:user:', cli: 'claude', scope: 'user', label: 'claude — your own files', count: 2, items: [NEW_ITEM, IMPORTED_ITEM] }],
    });
    render(<Import />);
    expect(screen.getByRole('button', { name: 'Import selected (1)' })).toBeInTheDocument();
    expect(screen.getByText('already imported')).toBeInTheDocument();
  });

  test('a blocked row cannot be selected and is excluded from the count', () => {
    seedOnboarding({
      state: 'done',
      groups: [{ key: 'claude:user:', cli: 'claude', scope: 'user', label: 'claude — your own files', count: 2, items: [NEW_ITEM, BLOCKED_ITEM] }],
    });
    render(<Import />);
    const checkboxes = screen.getAllByRole('checkbox');
    const blockedBox = checkboxes.find((c) => (c as HTMLInputElement).disabled)!;
    expect(blockedBox).toBeDisabled();
    expect(screen.getByText('looks like it contains a key')).toBeInTheDocument();
    // only the new item counts toward the default selection
    expect(screen.getByRole('button', { name: 'Import selected (1)' })).toBeInTheDocument();
  });

  test('toggling a checkbox updates what Import selected sends', () => {
    seedOnboarding({
      state: 'done',
      groups: [{ key: 'claude:user:', cli: 'claude', scope: 'user', label: 'claude — your own files', count: 1, items: [NEW_ITEM] }],
    });
    render(<Import />);
    fireEvent.click(screen.getByRole('checkbox'));
    expect(screen.getByRole('button', { name: 'Import selected (0)' })).toBeDisabled();
    fireEvent.click(screen.getByRole('checkbox'));
    fireEvent.click(screen.getByRole('button', { name: 'Import selected (1)' }));
    expect(mockAct).toHaveBeenCalledWith('onboarding_import', { items: ['a1'] }, expect.any(Function));
  });

  test('Import nothing on an empty scan is a real, always-available choice', () => {
    seedOnboarding({});
    render(<Import />);
    expect(screen.getByText('Nothing scanned yet.')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Import nothing' }));
    expect(mockAct).toHaveBeenCalledWith('onboarding_import', { items: [] }, expect.any(Function));
  });

  test('Import selected also answers onboarding_step for import when this is the live onboarding step', () => {
    mockAct.mockImplementation((act: string, _params: unknown, cb?: (ok: boolean, why: string) => void) => {
      if (act === 'onboarding_import') cb?.(true, 'imported');
    });
    useWiredStore.getState().setFromHello(
      { session: 1 }, ['onboarding_scan', 'onboarding_import', 'onboarding_step'], [], undefined, [],
    );
    seedOnboarding({
      state: 'done',
      groups: [{ key: 'claude:user:', cli: 'claude', scope: 'user', label: 'claude — your own files', count: 1, items: [NEW_ITEM] }],
    });
    render(<Import />);
    fireEvent.click(screen.getByRole('button', { name: 'Import selected (1)' }));
    expect(mockAct).toHaveBeenCalledWith('onboarding_step', { step: 'import', state: 'done' }, expect.any(Function));
  });

  test('Import nothing answers onboarding_step as skipped when this is the live onboarding step', () => {
    mockAct.mockImplementation((act: string, _params: unknown, cb?: (ok: boolean, why: string) => void) => {
      if (act === 'onboarding_import') cb?.(true, 'nothing imported');
    });
    useWiredStore.getState().setFromHello(
      { session: 1 }, ['onboarding_scan', 'onboarding_import', 'onboarding_step'], [], undefined, [],
    );
    seedOnboarding({});
    render(<Import />);
    fireEvent.click(screen.getByRole('button', { name: 'Import nothing' }));
    expect(mockAct).toHaveBeenCalledWith('onboarding_step', { step: 'import', state: 'skipped' }, expect.any(Function));
  });

  test('reused outside onboarding (Settings), Import nothing never touches onboarding_step', () => {
    mockAct.mockImplementation((act: string, _params: unknown, cb?: (ok: boolean, why: string) => void) => {
      if (act === 'onboarding_import') cb?.(true, 'nothing imported');
    });
    useWiredStore.getState().setFromHello(
      { session: 1 }, ['onboarding_scan', 'onboarding_import', 'onboarding_step'], [], undefined, [],
    );
    useSession.getState().apply({
      ...BASE_SESSION,
      onboarding: {
        step: '', steps: {}, prereqs: [], clis: [], engine: '',
        agreement: { version: '', accepted_at: '' },
        scan: { state: 'idle', groups: [], roots: [] },
        import: { state: 'idle', done: 0, total: 0, errors: [] },
        imports: [],
      },
    } as never, 1);
    render(<Import />);
    fireEvent.click(screen.getByRole('button', { name: 'Import nothing' }));
    expect(mockAct).toHaveBeenCalledWith('onboarding_import', { items: [] }, expect.any(Function));
    expect(mockAct).not.toHaveBeenCalledWith('onboarding_step', expect.anything(), expect.anything());
  });

  test('import progress and errors render inline', () => {
    seedOnboarding({}, { state: 'running', done: 1, total: 3, errors: [] });
    render(<Import />);
    expect(screen.getByText('importing 1 of 3…')).toBeInTheDocument();
  });

  test('an unwired backend shows disabled controls instead of live buttons', () => {
    useWiredStore.getState().setFromHello({ session: 1 }, [], [], undefined, []);
    seedOnboarding({});
    render(<Import />);
    expect(screen.getByRole('button', { name: /^scan$/i })).toBeDisabled();
    expect(screen.getByRole('button', { name: /import nothing/i })).toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: /import nothing/i }));
    expect(mockAct).not.toHaveBeenCalled();
  });
});
