/** Engine.tsx's Continue control (bug fix: engine used to be a dead end —
 *  choosing a CLI never advanced the first run past this screen). */
import { fireEvent, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { renderWithProviders as render } from '../../testUtils';
import { useSession } from '../../store/slices';
import { useWiredStore } from '../../store/wired';
import { Engine } from './Engine';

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
    { session: 1 },
    ['onboarding_engine', 'onboarding_step', 'refresh_engine_status', 'cli_login'],
    [], undefined, [],
  );
});

afterEach(() => {
  vi.restoreAllMocks();
  useSession.getState().apply(BASE_SESSION, -1);
});

function seedEngine(engine: string, clis: Array<Record<string, unknown>> = []) {
  useSession.getState().apply({
    ...BASE_SESSION,
    onboarding: {
      step: 'engine', steps: {}, prereqs: [], clis, engine,
      agreement: { version: '', accepted_at: '' },
      scan: { state: 'idle', groups: [], roots: [] },
      import: { state: 'idle', done: 0, total: 0, errors: [] },
      imports: [],
    },
  } as never, 1);
}

describe('Engine', () => {
  test('Continue sends onboarding_step done once an engine is picked', () => {
    seedEngine('claude');
    render(<Engine />);
    const button = screen.getByRole('button', { name: /^continue$/i });
    expect(button).toBeEnabled();
    fireEvent.click(button);
    expect(mockAct).toHaveBeenCalledWith(
      'onboarding_step', { step: 'engine', state: 'done' }, expect.any(Function),
    );
  });

  test('Continue stays enabled and sends skipped when nothing is picked', () => {
    seedEngine('', []);
    render(<Engine />);
    const button = screen.getByRole('button', { name: /^continue$/i });
    expect(button).toBeEnabled();
    fireEvent.click(button);
    expect(mockAct).toHaveBeenCalledWith(
      'onboarding_step', { step: 'engine', state: 'skipped' }, expect.any(Function),
    );
  });

  test('an unwired backend shows a disabled Continue instead of a live one', () => {
    useWiredStore.getState().setFromHello({ session: 1 }, [], [], undefined, []);
    seedEngine('');
    render(<Engine />);
    expect(screen.getByRole('button', { name: /^continue$/i })).toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: /^continue$/i }));
    expect(mockAct).not.toHaveBeenCalled();
  });
});
