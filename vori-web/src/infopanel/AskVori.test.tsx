import { act, fireEvent, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { renderWithProviders } from '../testUtils';
import { useLive } from '../store/live';
import { infoContent, type InfoSurface } from './content';
import { askPhrases } from './askPhrases';
import { askHelpField, askText } from '../help/AskVoriButton';

type Ack = (ok: boolean, why?: string) => void;
const mockAct = vi.fn<(name: string, payload: unknown, cb: Ack) => string>();
vi.mock('../connection/connection', () => ({
  connection: { act: (name: string, payload: unknown, cb: Ack) => mockAct(name, payload, cb), query: vi.fn() },
}));
const bp = { desktop: false };
vi.mock('../scratchpad/panel', async (orig) => ({ ...(await orig<object>()), useIsDesktop: () => bp.desktop }));

const { InfoIcon } = await import('./InfoIcon');

function openPanel(surface: InfoSurface) {
  renderWithProviders(<MemoryRouter><InfoIcon surface={surface} /></MemoryRouter>);
  fireEvent.click(screen.getByRole('button', { name: `about ${infoContent()[surface].title}` }));
  return screen.getByRole('dialog');
}

beforeEach(() => {
  mockAct.mockReset();
  mockAct.mockReturnValue('rid-1');
  bp.desktop = false;
  useLive.setState({ conn: 'live' });
});

describe('Ask Ginu in the info panel (390 px: the phone sheet)', () => {
  beforeEach(() => { window.innerWidth = 390; });

  it('sits in the title row and sends the phrase with the surface as a structured field', async () => {
    const dialog = openPanel('scratchpad');
    const button = screen.getByRole('button', { name: /Ask Ginu/ });
    expect(button.parentElement?.textContent).toContain('Scratchpad');
    expect(button.className).toContain('vori-tap-min');
    fireEvent.click(button);
    expect(mockAct).toHaveBeenCalledTimes(1);
    const [name, payload] = mockAct.mock.calls[0];
    expect(name).toBe('say');
    expect(payload).toEqual({ text: 'Explain the scratchpad to me.', help: { surface: 'scratchpad' } });
    expect((payload as { text: string }).text).not.toContain('scratchpad]');
    expect(dialog.isConnected).toBe(true);
    act(() => mockAct.mock.calls[0][2](true));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  });

  it('spins while in flight and cannot double-send', () => {
    openPanel('memory');
    const button = screen.getByRole('button', { name: /Ask Ginu/ });
    fireEvent.click(button);
    fireEvent.click(button);
    expect(mockAct).toHaveBeenCalledTimes(1);
    expect(button.getAttribute('aria-busy')).toBe('true');
  });

  it('stays open and says why when the send fails', async () => {
    openPanel('memory');
    fireEvent.click(screen.getByRole('button', { name: /Ask Ginu/ }));
    act(() => mockAct.mock.calls[0][2](false, 'session is busy'));
    await waitFor(() => expect(useLive.getState().toasts.some((t) => t.error && /busy/.test(t.text))).toBe(true));
    expect(screen.getByRole('dialog')).toBeTruthy();
  });

  it('is disabled with a reason, not hidden, when the session is not connected', () => {
    useLive.setState({ conn: 'connecting' });
    openPanel('tasks');
    const button = screen.getByRole('button', { name: /Ask Ginu/ }) as HTMLButtonElement;
    expect(button.disabled).toBe(true);
    expect(button.title).toMatch(/Not connected/);
  });

  it('is absent during onboarding, which is not a session yet', () => {
    openPanel('onboarding-engine');
    expect(screen.queryByRole('button', { name: /Ask Ginu/ })).toBeNull();
  });
});

describe('the phrase table', () => {
  it('has a real question for every info-panel surface, naming the thing and never the product', () => {
    const surfaces = Object.keys(infoContent()) as InfoSurface[];
    const ASK_PHRASES = askPhrases();
    expect(Object.keys(ASK_PHRASES).sort()).toEqual([...surfaces].sort());
    for (const s of surfaces) {
      const phrase = ASK_PHRASES[s];
      expect(phrase, s).toMatch(/^[A-Z].{8,}[?.]$/);
      expect(phrase.toLowerCase(), s).not.toContain('ginu');
      expect(phrase, s).not.toContain(s.includes('-') ? s : '\u0000');
    }
  });

  it('builds an article question and field from the article', () => {
    const target = { article: { slug: 'memory', title: 'Memory', block: 'dreamer' } };
    expect(askText(target)).toBe('Can you walk me through memory?');
    expect(askHelpField(target)).toEqual({ article: 'memory', block: 'dreamer' });
    expect(askHelpField({ article: { slug: 'phone', title: 'Your phone' } })).toEqual({ article: 'phone' });
  });
});
