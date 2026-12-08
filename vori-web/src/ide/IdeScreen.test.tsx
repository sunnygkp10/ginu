/**
 * T16 — `/ide/:id`. Lines come from the `ide` slice; in the VS Code host a
 * link click posts `{open, path, line}` to the parent; inline code the host
 * has not confirmed stays plain; an id that does not resolve refuses.
 */
import { act, fireEvent, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { beforeEach, describe, expect, test, vi } from 'vitest';
import type { IdeTab } from 'vori-types';
import { renderWithProviders as render } from '../testUtils';
import { setHostForTest, vscodeHost, type Host } from '../app/host';
import { dispatcher } from '../keys/dispatch';
import { useLive } from '../store/live';
import { useAgents, useIde } from '../store/slices';
import { useWiredStore } from '../store/wired';

const mockAct = vi.fn();
vi.mock('../connection/connection', () => ({
  connection: { act: (...a: unknown[]) => mockAct(...a), query: vi.fn() },
}));
vi.mock('../infopanel/InfoIcon', () => ({ InfoIcon: () => null }));

const { default: IdeScreen, HEARTBEAT_MS } = await import('./IdeScreen');

const FOLDER = '/work/app';

function tab(over: Partial<IdeTab> = {}): IdeTab {
  return {
    id: 'vscode-app-1', label: 'vscode-app-1', folder: FOLDER, title: 'parser fix',
    status: 'idle', connected: true, touching: [], model: 'auto', opened_at: 1,
    lines: [], ...over,
  };
}

function setTabs(...ts: IdeTab[]) {
  useIde.getState().apply({ tabs: Object.fromEntries(ts.map((t) => [t.id, t])) }, 1);
}

function mount(id = 'vscode-app-1') {
  return render(
    <MemoryRouter initialEntries={[`/ide/${id}?host=vscode&folder=${encodeURIComponent(FOLDER)}`]}>
      <Routes><Route path="/ide/:id" element={<IdeScreen />} /></Routes>
    </MemoryRouter>);
}

function fakeHost(over: Partial<Host> = {}): Host & Record<string, ReturnType<typeof vi.fn>> {
  return {
    kind: 'vscode', canOpen: true,
    openPath: vi.fn(), confirmPaths: vi.fn(async () => []),
    ready: vi.fn(), status: vi.fn(), reveal: vi.fn(), focusEditor: vi.fn(),
    notify: vi.fn(), openVori: vi.fn(), subscribe: vi.fn(() => () => {}),
    ...over,
  } as never;
}

beforeEach(() => {
  mockAct.mockReset();
  // ide_open resolves by default
  mockAct.mockImplementation((name: string, _p: unknown, ack?: (...a: unknown[]) => void) => {
    if (name === 'ide_open') ack?.(true, '1 chat', { folder: FOLDER, tabs: [{ id: 'vscode-app-1' }], active: 'vscode-app-1' });
    else ack?.(true, 'sent', null);
  });
  useLive.setState({ conn: 'live' });
  useWiredStore.setState({ acts: new Set(['ide_open', 'ide_say']) });
  useAgents.getState().apply({ agents: {}, scratchpad: {} }, 1);
  setTabs(tab());
});

describe('/ide/:id', () => {
  test('lines render from the ide slice, and the host hears ready and the status', async () => {
    const host = fakeHost();
    setHostForTest(host);
    setTabs(tab({ status: 'running', lines: [
      { kind: 'you', text: 'fix the parser' },
      { kind: 'claude', text: 'Done — it was off by one.' },
      { kind: 'tool', text: '✎ src/a.ts +3 −1', path: `${FOLDER}/src/a.ts`, line: 42 },
    ] }));
    mount();
    expect(await screen.findByText('fix the parser')).toBeInTheDocument();
    expect(screen.getByText('Done — it was off by one.')).toBeInTheDocument();
    expect(mockAct).toHaveBeenCalledWith('ide_open', { folder: FOLDER, tab_id: 'vscode-app-1' }, expect.any(Function));
    expect(host.ready).toHaveBeenCalledWith(['ide_open', 'ide_say']);
    expect(host.status).toHaveBeenCalledWith({
      state: 'busy', tabs: [{ id: 'vscode-app-1', title: 'parser fix', state: 'busy' }], front: 'vscode-app-1' });
    // Stop is offered only while busy
    expect(screen.getByRole('button', { name: 'Stop' })).toBeInTheDocument();
  });

  test('a spoken line is labelled, a withdrawn one struck, and queued speech waits as a chip', async () => {
    setHostForTest(fakeHost());
    setTabs(tab({ status: 'running', pending: ['and add a test'], lines: [
      { kind: 'you', text: 'typed it' },
      { kind: 'you', text: 'why does this fail', via: 'voice' },
      { kind: 'you', text: 'what is on my calendar', via: 'voice', withdrawn: true },
    ] }));
    mount();
    const typed = (await screen.findByText('typed it')).closest('[data-kind="you"]')!;
    expect(typed.textContent).toBe('typed it');
    const spoken = screen.getByText('why does this fail').closest('[data-kind="you"]')!;
    expect(spoken.textContent).toContain('spoken');
    expect(spoken.textContent).not.toContain('withdrawn');
    const back = screen.getByText('what is on my calendar');
    expect(back.className).toContain('line-through');
    expect(back.closest('[data-kind="you"]')!.textContent).toContain('spoken · withdrawn');
    const chips = screen.getAllByTestId('ide-voice-pending');
    expect(chips).toHaveLength(1);
    expect(chips[0].textContent).toContain('and add a test');
    expect(chips[0].textContent).toContain('after this turn');
  });

  test('an engine with no pending field draws no chips', async () => {
    setHostForTest(fakeHost());
    setTabs(tab({ lines: [{ kind: 'you', text: 'hello' }] }));
    mount();
    await screen.findByText('hello');
    expect(screen.queryByTestId('ide-voice-pending')).toBeNull();
  });

  test('in the VS Code host a link click posts {open, path, line} to the parent', async () => {
    const parent = { postMessage: vi.fn() };
    setHostForTest(vscodeHost(parent));
    setTabs(tab({ lines: [{ kind: 'tool', text: '✎ src/a.ts +3 −1', path: `${FOLDER}/src/a.ts`, line: 42 }] }));
    mount();
    fireEvent.click(await screen.findByText('✎ src/a.ts +3 −1'));
    expect(parent.postMessage).toHaveBeenCalledWith(
      { v: 1, type: 'open', path: `${FOLDER}/src/a.ts`, line: 42 }, '*');
  });

  test('inline code links only once the host confirms it; unconfirmed stays plain', async () => {
    const host = fakeHost({
      confirmPaths: vi.fn(async () => [{ path: 'src/a.ts', abs: `${FOLDER}/src/a.ts` }]) as never,
    });
    setHostForTest(host);
    setTabs(tab({ lines: [{ kind: 'claude', text: 'See `src/a.ts:7` and `src/ghost.ts`.' }] }));
    mount();
    await screen.findByText('src/a.ts:7');
    // the node is re-parented under a button once the host answers
    await waitFor(() => expect(screen.getByText('src/a.ts:7').closest('button')).not.toBeNull());
    fireEvent.click(screen.getByText('src/a.ts:7'));
    expect(host.openPath).toHaveBeenCalledWith(`${FOLDER}/src/a.ts`, 7);
    expect(host.confirmPaths).toHaveBeenCalledWith(['src/a.ts', 'src/ghost.ts']);
    expect(screen.getByText('src/ghost.ts').closest('button')).toBeNull();
  });

  test('assistant replies are rendered as markdown, not shown raw', async () => {
    setHostForTest(fakeHost());
    setTabs(tab({ lines: [{ kind: 'claude', text: '## Plan\n\nDo **this** first:\n\n- one\n- two\n\n```py\nprint(1)\n```' }] }));
    const { container } = mount();
    await screen.findByText('Plan');
    expect(container.querySelector('[data-kind="claude"] strong')?.textContent).toBe('this');
    expect(container.querySelectorAll('[data-kind="claude"] li').length).toBe(2);
    expect(container.querySelector('[data-kind="claude"] pre')?.textContent).toBe('print(1)');
    expect(container.textContent).not.toContain('**');
    expect(container.textContent).not.toContain('## ');
  });

  test('a host that cannot open files (browser) shows plain text, no link', async () => {
    setHostForTest(fakeHost({ kind: 'browser', canOpen: false }));
    setTabs(tab({ lines: [
      { kind: 'tool', text: '✎ src/a.ts', path: `${FOLDER}/src/a.ts`, line: 1 },
      { kind: 'claude', text: 'see `src/a.ts`' }] }));
    mount();
    expect((await screen.findByText('✎ src/a.ts')).closest('button')).toBeNull();
    expect(screen.getByText('src/a.ts').closest('button')).toBeNull();
  });

  test('an id that does not resolve refuses, offers a new chat, and never rebinds', async () => {
    setHostForTest(fakeHost());
    mockAct.mockImplementation((name: string, _p: unknown, ack?: (...a: unknown[]) => void) => {
      if (name === 'ide_open') ack?.(false, "no open chat 'gone' in /work/app — start a new chat instead", null);
      else if (name === 'ide_new_tab') ack?.(true, 'vscode-app-3', { tab: { id: 'vscode-app-3' }, tabs: [] });
    });
    mount('gone');
    expect(await screen.findByText(/no open chat 'gone'/)).toBeInTheDocument();
    expect(screen.queryByLabelText('Message Ginu')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Start a new chat' }));
    expect(mockAct).toHaveBeenCalledWith('ide_new_tab', { folder: FOLDER }, expect.any(Function));
    // nothing but ide_open and the explicit new-chat act was ever sent
    expect(mockAct.mock.calls.map((c) => c[0])).toEqual(['ide_open', 'ide_new_tab']);
  });

  test('sending is ide_say for this tab; a selection chip rides as a reference; Stop interrupts', async () => {
    let selection: ((e: unknown) => void) | undefined;
    const host = fakeHost({ subscribe: vi.fn((cb) => { selection = cb; return () => {}; }) as never });
    setHostForTest(host);
    setTabs(tab({ status: 'running' }));
    mount();
    const box = await screen.findByLabelText('Message Ginu');
    await act(async () => selection?.({ type: 'selection', selection: { ref: { path: `${FOLDER}/src/parse.ts`, from: 80, to: 95 }, ask: true } }));
    expect(screen.getByTestId('ide-chip')).toHaveTextContent('parse.ts 80–95');
    expect(document.activeElement).toBe(box);
    fireEvent.change(box, { target: { value: 'why does this fail?' } });
    fireEvent.keyDown(box, { key: 'Enter', code: 'Enter' });
    expect(mockAct).toHaveBeenCalledWith('ide_say', {
      tab_id: 'vscode-app-1', text: `[selection: ${FOLDER}/src/parse.ts:80-95]\nwhy does this fail?` }, expect.any(Function));
    fireEvent.click(screen.getByRole('button', { name: 'Stop' }));
    expect(mockAct).toHaveBeenCalledWith('ide_interrupt', { tab_id: 'vscode-app-1' });
  });

  test('Shift+Enter does not send, and Enter in an empty composer sends nothing', async () => {
    setHostForTest(fakeHost());
    mount();
    const box = await screen.findByLabelText('Message Ginu');
    mockAct.mockClear();
    fireEvent.change(box, { target: { value: 'two lines' } });
    fireEvent.keyDown(box, { key: 'Enter', code: 'Enter', shiftKey: true });
    expect(mockAct).not.toHaveBeenCalled();
    fireEvent.change(box, { target: { value: '   ' } });
    fireEvent.keyDown(box, { key: 'Enter', code: 'Enter' });
    expect(mockAct).not.toHaveBeenCalled();
  });

  test('Shift+Enter inserts a newline at the caret; unbinding send makes Enter send nothing', async () => {
    setHostForTest(fakeHost());
    mount();
    const box = await screen.findByLabelText('Message Ginu') as HTMLTextAreaElement;
    fireEvent.change(box, { target: { value: 'ab' } });
    box.setSelectionRange(1, 1);
    fireEvent.keyDown(box, { key: 'Enter', code: 'Enter', shiftKey: true });
    expect(box.value).toBe('a\nb');
    mockAct.mockClear();
    dispatcher.setBindings({ ...dispatcher.getBindings(), 'conversation.send': null });
    fireEvent.keyDown(box, { key: 'Enter', code: 'Enter' });
    expect(mockAct).not.toHaveBeenCalled();
    dispatcher.applyOverrides(undefined);
  });

  test('a composing Enter (IME) does not send', async () => {
    setHostForTest(fakeHost());
    mount();
    const box = await screen.findByLabelText('Message Ginu');
    mockAct.mockClear();
    fireEvent.change(box, { target: { value: 'こんにちは' } });
    fireEvent.keyDown(box, { key: 'Enter', code: 'Enter', isComposing: true });
    expect(mockAct).not.toHaveBeenCalled();
  });

  test('a refused send returns the text to the composer with the reason', async () => {
    setHostForTest(fakeHost());
    mount();
    mockAct.mockImplementation((_n: string, _p: unknown, ack?: (...a: unknown[]) => void) => ack?.(false, 'chat is parked', null));
    const box = await screen.findByLabelText('Message Ginu');
    fireEvent.change(box, { target: { value: 'hello' } });
    fireEvent.keyDown(box, { key: 'Enter', code: 'Enter' });
    expect(await screen.findByRole('alert')).toHaveTextContent('chat is parked');
    expect((box as HTMLTextAreaElement).value).toBe('hello');
  });

  test('the team strip lists live lanes this chat started and opens the board', async () => {
    const host = fakeHost();
    setHostForTest(host);
    useAgents.getState().apply({ agents: {
      'tests-port': { label: 'tests-port', status: 'running', origin: 'ide:vscode-app-1', title: 'port tests' },
      'other': { label: 'other', status: 'running', origin: 'ide:vscode-zzz-1' },
      'old': { label: 'old', status: 'finished', origin: 'ide:vscode-app-1' },
    }, scratchpad: {} } as never, 2);
    mount();
    fireEvent.click(await screen.findByText(/port tests/));
    expect(host.openVori).toHaveBeenCalledWith('/tasks?task=tests-port');
    expect(screen.getByTestId('ide-team')).not.toHaveTextContent('other');
    expect(screen.getByTestId('ide-team')).not.toHaveTextContent('old');
  });

  test('an engine without ide_open says so rather than hanging', async () => {
    setHostForTest(fakeHost());
    useWiredStore.setState({ acts: new Set(['say']) });
    mount();
    expect(await screen.findByText(/too old for VS Code chats/)).toBeInTheDocument();
    expect(mockAct).not.toHaveBeenCalled();
  });

  test('the host\'s focus is reported as ide_focus with the host\'s stamp and the tab in front', async () => {
    useWiredStore.setState({ acts: new Set(['ide_open', 'ide_say', 'ide_focus']) });
    let emit: (e: never) => void = () => {};
    const host = fakeHost({ subscribe: vi.fn((cb) => { emit = cb as never; return () => {}; }) });
    setHostForTest(host);
    mount();
    await waitFor(() => expect(host.ready).toHaveBeenCalled());
    act(() => emit({ type: 'focus', focused: true, ts: 1234 } as never));
    expect(mockAct).toHaveBeenCalledWith('ide_focus', { focused: true, tab: 'vscode-app-1', ts: 1234 }, expect.any(Function));
    act(() => emit({ type: 'focus', focused: false, ts: 1300 } as never));
    expect(mockAct).toHaveBeenCalledWith('ide_focus', { focused: false, tab: 'vscode-app-1', ts: 1300 }, expect.any(Function));
  });

  test('an engine without ide_focus is told nothing', async () => {
    useWiredStore.setState({ acts: new Set(['ide_open', 'ide_say']) });
    let emit: (e: never) => void = () => {};
    const host = fakeHost({ subscribe: vi.fn((cb) => { emit = cb as never; return () => {}; }) });
    setHostForTest(host);
    mount();
    await waitFor(() => expect(host.ready).toHaveBeenCalled());
    act(() => emit({ type: 'focus', focused: true, ts: 1 } as never));
    expect(mockAct.mock.calls.some((c) => c[0] === 'ide_focus')).toBe(false);
  });

  test('the window heartbeats while open and says goodbye when the page goes', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    try {
      useWiredStore.setState({ acts: new Set(['ide_open', 'ide_say', 'ide_alive', 'ide_detach']) });
      setHostForTest(fakeHost());
      setTabs(tab());
      render(
        <MemoryRouter initialEntries={[`/ide/vscode-app-1?host=vscode&win=sess-9&folder=${encodeURIComponent(FOLDER)}`]}>
          <Routes><Route path="/ide/:id" element={<IdeScreen />} /></Routes>
        </MemoryRouter>);
      await screen.findByLabelText('Message Ginu');
      const beats = () => mockAct.mock.calls.filter((c) => c[0] === 'ide_alive');
      expect(beats()).toHaveLength(1);
      expect(beats()[0][1]).toEqual({ win: 'sess-9', folder: FOLDER });
      vi.advanceTimersByTime(HEARTBEAT_MS * 2);
      expect(beats()).toHaveLength(3);
      window.dispatchEvent(new Event('pagehide'));
      expect(mockAct.mock.calls.some((c) => c[0] === 'ide_detach' && (c[1] as { win: string }).win === 'sess-9')).toBe(true);
    } finally { vi.useRealTimers(); }
  });

  test('an engine that does not know ide_alive is not sent it', async () => {
    setHostForTest(fakeHost());
    setTabs(tab());
    render(
      <MemoryRouter initialEntries={[`/ide/vscode-app-1?host=vscode&win=sess-9&folder=${encodeURIComponent(FOLDER)}`]}>
        <Routes><Route path="/ide/:id" element={<IdeScreen />} /></Routes>
      </MemoryRouter>);
    await screen.findByLabelText('Message Ginu');
    expect(mockAct.mock.calls.some((c) => c[0] === 'ide_alive')).toBe(false);
  });
});
