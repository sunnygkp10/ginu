import { fireEvent, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { renderWithProviders as render } from '../testUtils';
import { connection } from '../connection/connection';
import { useSession } from '../store/slices';
import { useWiredStore } from '../store/wired';
import { IncognitoBanner, IncognitoMark, IncognitoToggle, INCOGNITO_NOTICE } from './Incognito';

vi.mock('../connection/connection', () => ({ connection: { act: vi.fn() } }));

const setIncognito = (v: boolean | undefined) =>
  useSession.setState((s) => ({ data: { ...s.data, incognito: v as boolean } }));

beforeEach(() => {
  vi.clearAllMocks();
  setIncognito(false);
  useWiredStore.getState().setFromHello({ session: 1 }, ['session_command']);
});

describe('incognito surface', () => {
  it('the toggle asks the backend for on, then off', () => {
    const { rerender } = render(<IncognitoToggle />);
    fireEvent.click(screen.getByRole('button', { name: 'turn incognito on' }));
    expect(connection.act).toHaveBeenCalledWith('session_command', { name: 'incognito', arg: 'on' }, expect.any(Function));
    setIncognito(true);
    rerender(<IncognitoToggle />);
    expect(screen.getByRole('button', { name: 'turn incognito off' }).getAttribute('aria-pressed')).toBe('true');
  });

  it('the toggle is absent when the server serves no session_command', () => {
    useWiredStore.getState().setFromHello({ session: 1 }, ['pause'], undefined, undefined, undefined, undefined);
    useWiredStore.setState({ acts: new Set(['pause']) });
    render(<IncognitoToggle />);
    expect(screen.queryByRole('button')).toBeNull();
  });

  it('banner and mark show only while on, with the honest copy', () => {
    const { rerender } = render(<><IncognitoBanner /><IncognitoMark /></>);
    expect(screen.queryByTestId('incognito-banner')).toBeNull();
    expect(screen.queryByTestId('incognito-mark')).toBeNull();
    setIncognito(true);
    rerender(<><IncognitoBanner /><IncognitoMark /></>);
    expect(screen.getByTestId('incognito-banner').textContent).toBe(INCOGNITO_NOTICE);
    expect(INCOGNITO_NOTICE).toBe('Incognito — Ginu saves nothing from here. Your model provider or organisation may still log requests.');
    expect(screen.getByTestId('incognito-mark')).toBeTruthy();
  });

  it('an old backend with no incognito field reads as off', () => {
    setIncognito(undefined);
    render(<><IncognitoBanner /><IncognitoMark /></>);
    expect(screen.queryByTestId('incognito-banner')).toBeNull();
  });
});
