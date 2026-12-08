import { fireEvent, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { useFeedbackShell } from '../../feedback/FeedbackModule';
import { useWiredStore } from '../../store/wired';
import { renderWithProviders } from '../../testUtils';
import { useLive } from '../../store/live';
import { useSession } from '../../store/slices';
import { useTour } from '../../tours/store';

type Ack = (ok: boolean, why?: string) => void;
const mockAct = vi.fn<(name: string, payload: unknown, cb: Ack) => string>(() => 'rid');
vi.mock('../../connection/connection', () => ({
  connection: { act: (name: string, payload: unknown, cb: Ack) => mockAct(name, payload, cb), query: vi.fn() },
}));
import HelpScreen from './HelpScreen';
import { HelpSettingsRow } from '../../help/HelpEntry';
import { HelpMenu } from '../../help/HelpMenu';
import { HELP_ARTICLES, filterArticles } from '../../help/help';

const bp = { desktop: true };
vi.mock('../../app/useBreakpoint', () => ({ useIsDesktop: () => bp.desktop }));

function at(path: string) {
  return renderWithProviders(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path="/help" element={<HelpScreen />} />
        <Route path="/help/:slug" element={<HelpScreen />} />
        <Route path="/" element={<div data-testid="home" />} />
      </Routes>
    </MemoryRouter>,
  );
}

beforeEach(() => {
  bp.desktop = true;
  Element.prototype.scrollIntoView = vi.fn();
});

describe('help page', () => {
  it('lists every synced article and opens the first on desktop', () => {
    at('/help');
    for (const a of HELP_ARTICLES) expect(screen.getAllByText(a.title).length).toBeGreaterThan(0);
    expect(document.querySelector('[data-help-article]')?.getAttribute('data-help-article')).toBe(HELP_ARTICLES[0].slug);
  });

  it('renders an article as its blocks, with anchors the brain uses too', () => {
    at('/help/memory');
    expect(screen.getByRole('heading', { level: 1, name: 'Memory' })).toBeTruthy();
    expect(document.getElementById('help-dreamer')).toBeTruthy();
    expect(screen.getByText('Run a memory pass with the dreamer')).toBeTruthy();
  });

  it('scrolls to the block named in the hash', () => {
    const spy = vi.fn();
    Element.prototype.scrollIntoView = spy;
    at('/help/memory#dreamer');
    expect(spy.mock.contexts.some((el) => (el as HTMLElement).id === 'help-dreamer')).toBe(true);
  });

  it('filters by every typed word, and says when nothing matches', () => {
    at('/help');
    const box = screen.getByLabelText('filter the guide');
    fireEvent.change(box, { target: { value: 'tmux' } });
    const nav = screen.getByRole('navigation', { name: 'Guide articles' });
    expect(nav.textContent).toContain('Shell');
    expect(nav.textContent).not.toContain('Attention');
    fireEvent.change(box, { target: { value: 'zzzqqq' } });
    expect(screen.getByText('Nothing in the guide matches that')).toBeTruthy();
  });

  it('on a phone shows the list at /help and only the article at /help/:slug', () => {
    bp.desktop = false;
    const { unmount } = at('/help');
    expect(screen.getByLabelText('filter the guide')).toBeTruthy();
    expect(document.querySelector('[data-help-article]')).toBeNull();
    unmount();
    at('/help/shell');
    expect(screen.queryByLabelText('filter the guide')).toBeNull();
    expect(document.querySelector('[data-help-article]')?.getAttribute('data-help-article')).toBe('shell');
  });

  it('refuses an unknown slug rather than showing a nearby article', () => {
    at('/help/nope');
    expect(screen.getByText(/There is no guide article called/)).toBeTruthy();
    expect(document.querySelector('[data-help-article]')).toBeNull();
  });

  it('never carries site-only furniture', () => {
    const text = JSON.stringify(HELP_ARTICLES);
    expect(text).not.toMatch(/"(diagram|visual|lookup)"/);
    expect(filterArticles('')).toHaveLength(HELP_ARTICLES.length);
  });
});

describe('help doors', () => {
  it('the top-bar menu and the phone settings row both go to /help, with no backend gate', () => {
    renderWithProviders(<MemoryRouter><HelpMenu /><HelpSettingsRow /></MemoryRouter>);
    expect(screen.getByRole('link').getAttribute('href')).toBe('/help');
    fireEvent.click(screen.getByRole('button', { name: 'help and feedback' }));
    expect(screen.getByRole('menuitem', { name: 'Help' })).toBeTruthy();
  });

  it('the page carries its own info icon', () => {
    at('/help');
    expect(screen.getByRole('button', { name: /info|about this|help/i })).toBeTruthy();
  });
});

describe('help menu strip', () => {
  it('links shortcuts and what is new on desktop, and hides bug until feedback is wired', () => {
    useWiredStore.setState({ ready: true, acts: new Set() } as never);
    at('/help');
    const strip = screen.getByRole('navigation', { name: 'Help menu' });
    const hrefs = [...strip.querySelectorAll('a')].map((a) => a.getAttribute('href'));
    expect(hrefs).toEqual(['/settings/shortcuts', '/settings/updates']);
    expect(strip.textContent).not.toContain('Report a bug');
    expect(strip.textContent).not.toContain('Take the tour');
  });

  it('Report a bug opens feedback straight into the bug form', () => {
    useWiredStore.setState({ ready: true, acts: new Set(['feedback_excerpt', 'feedback_submit']) } as never);
    at('/help');
    fireEvent.click(screen.getByRole('button', { name: /Report a bug/ }));
    expect(useFeedbackShell.getState()).toMatchObject({ open: true, mode: 'bug' });
  });

  it('a phone gets no keyboard shortcuts row', () => {
    bp.desktop = false;
    at('/help');
    expect(screen.getByRole('navigation', { name: 'Help menu' }).textContent).not.toContain('Keyboard shortcuts');
  });
});

describe('Ask Ginu on an article', () => {
  it('asks about the article by id and goes Home once the turn is taken', async () => {
    useLive.setState({ conn: 'live' });
    mockAct.mockClear();
    at('/help/phone');
    fireEvent.click(screen.getByRole('button', { name: /Ask Ginu/ }));
    const [name, payload, ack] = mockAct.mock.calls[0];
    expect(name).toBe('say');
    expect(payload).toEqual({ text: 'Can you walk me through your phone?', help: { article: 'phone' } });
    expect(screen.queryByTestId('home')).toBeNull();
    const { act } = await import('@testing-library/react');
    act(() => ack(true));
    expect(screen.getByTestId('home')).toBeTruthy();
  });
});

describe('Take the tour on the help page', () => {
  it('shows when the engine publishes tours, and starts the first-run tour', () => {
    useSession.setState((st) => ({ data: { ...st.data, tour: { offer: false } } }) as never);
    useTour.setState({ run: null } as never);
    mockAct.mockClear();
    at('/help');
    fireEvent.click(screen.getByRole('button', { name: /Take the tour/ }));
    expect(mockAct.mock.calls[0].slice(0, 2)).toEqual(['session_command', { name: 'tour', arg: 'first-run' }]);
  });

  it('is absent while a tour is already running', () => {
    useSession.setState((st) => ({ data: { ...st.data, tour: { offer: false } } }) as never);
    useTour.setState({ run: {} } as never);
    at('/help');
    expect(screen.queryByRole('button', { name: /Take the tour/ })).toBeNull();
    useTour.setState({ run: null } as never);
  });
});

