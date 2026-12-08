/**
 * T31 — the tab strip, the model picker and the sub-agent lines of `/ide/:id`.
 */
import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { fireEvent, screen, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { beforeEach, describe, expect, test, vi } from 'vitest';
import type { IdeTab, ModelOption } from 'vori-types';
import { renderWithProviders as render } from '../testUtils';
import { setHostForTest, type Host } from '../app/host';
import { dispatcher } from '../keys/dispatch';
import { useLive } from '../store/live';
import { useAgents, useIde } from '../store/slices';
import { useWiredStore } from '../store/wired';

const mockAct = vi.fn();
vi.mock('../connection/connection', () => ({
  connection: { act: (...a: unknown[]) => mockAct(...a), query: vi.fn() },
}));
vi.mock('../infopanel/InfoIcon', () => ({ InfoIcon: () => null }));

const { default: IdeScreen } = await import('./IdeScreen');

const FOLDER = '/work/app';

function tab(over: Partial<IdeTab> = {}): IdeTab {
  return {
    id: 'vscode-app-1', label: 'vscode-app-1', folder: FOLDER, title: 'parser fix',
    status: 'idle', connected: true, touching: [], model: 'alpha-1', effort: '', platform: 'one',
    opened_at: 1, lines: [], ...over,
  };
}

// Deliberately not real model names: the screen must show whatever the slice says.
const OPTIONS: ModelOption[] = [
  { platform: 'one', tier: 'light', tiers: ['light'], model: 'alpha-1', effort: '', roles: [], available: true, reason: '' },
  { platform: 'one', tier: 'deep', tiers: ['deep'], model: 'alpha-2', effort: 'high', roles: [], available: true, reason: '' },
  { platform: 'two', tier: 'standard', tiers: ['standard'], model: 'beta-1', effort: '', roles: [], available: true, reason: '' },
  { platform: 'three', tier: 'light', tiers: ['light'], model: 'gamma-1', effort: '', roles: [], available: false, reason: 'no key for three' },
];

function setIde(tabs: IdeTab[], models: ModelOption[] = OPTIONS) {
  useIde.getState().apply({ tabs: Object.fromEntries(tabs.map((t) => [t.id, t])), models }, 1);
}

function mount(id = 'vscode-app-1') {
  return render(
    <MemoryRouter initialEntries={[`/ide/${id}?host=vscode&folder=${encodeURIComponent(FOLDER)}`]}>
      <Routes><Route path="/ide/:id" element={<IdeScreen />} /></Routes>
    </MemoryRouter>);
}

function fakeHost(): Host {
  return {
    kind: 'vscode', canOpen: true,
    openPath: vi.fn(), confirmPaths: vi.fn(async () => []),
    ready: vi.fn(), status: vi.fn(), reveal: vi.fn(), focusEditor: vi.fn(),
    notify: vi.fn(), openVori: vi.fn(), subscribe: vi.fn(() => () => {}),
  } as never;
}

const sent = (name: string) => mockAct.mock.calls.filter((c) => c[0] === name);

beforeEach(() => {
  mockAct.mockReset();
  mockAct.mockImplementation((name: string, _p: unknown, ack?: (...a: unknown[]) => void) => {
    if (name === 'ide_open') ack?.(true, '2 chats', { folder: FOLDER, tabs: [{ id: 'vscode-app-1' }] });
    else if (name === 'ide_new_tab') ack?.(true, 'vscode-app-9', { tab: { id: 'vscode-app-9' }, tabs: [] });
    else ack?.(true, 'ok', null);
  });
  setHostForTest(fakeHost());
  useLive.setState({ conn: 'live' });
  useWiredStore.setState({ acts: new Set(['ide_open', 'ide_say', 'ide_new_tab', 'ide_close', 'ide_rename', 'ide_set_model']) });
  useAgents.getState().apply({ agents: {}, scratchpad: {} }, 1);
});

describe('the tab strip', () => {
  test('lists this folder\'s chats only, marks the front one, and + sends ide_new_tab', async () => {
    setIde([tab(), tab({ id: 'vscode-app-2', label: 'vscode-app-2', title: 'second' }),
      tab({ id: 'vscode-zzz-1', label: 'vscode-zzz-1', folder: '/work/other', title: 'elsewhere' })]);
    mount();
    const strip = await screen.findByTestId('ide-tabs');
    expect(within(strip).getAllByRole('tab').map((t) => t.textContent)).toEqual(['parser fix', 'second']);
    expect(within(strip).getByRole('tab', { selected: true })).toHaveTextContent('parser fix');
    fireEvent.click(screen.getByRole('button', { name: 'New chat' }));
    expect(mockAct).toHaveBeenCalledWith('ide_new_tab', { folder: FOLDER }, expect.any(Function));
  });

  test('a tab that needs you carries a dot; the others do not', async () => {
    setIde([tab(), tab({ id: 'vscode-app-2', label: 'vscode-app-2', title: 'second', status: 'blocked' })]);
    mount();
    await screen.findByTestId('ide-tabs');
    const dots = screen.getAllByTestId('needs-you');
    expect(dots).toHaveLength(1);
    expect(dots[0].closest('[role="tab"]')).toHaveTextContent('second');
  });

  test('double-click renames: Enter sends ide_rename, Escape sends nothing', async () => {
    setIde([tab()]);
    mount();
    fireEvent.doubleClick(await screen.findByText('parser fix'));
    let box = screen.getByLabelText('Chat name');
    fireEvent.change(box, { target: { value: 'lexer work' } });
    fireEvent.keyDown(box, { key: 'Escape', code: 'Escape' });
    expect(sent('ide_rename')).toHaveLength(0);
    fireEvent.doubleClick(screen.getByText('parser fix'));
    box = screen.getByLabelText('Chat name');
    fireEvent.change(box, { target: { value: 'lexer work' } });
    fireEvent.keyDown(box, { key: 'Enter', code: 'Enter' });
    expect(mockAct).toHaveBeenCalledWith('ide_rename', { tab_id: 'vscode-app-1', title: 'lexer work' }, expect.any(Function));
  });

  test('F2 on a focused tab starts its rename; other keys and a tab-less F2 do nothing', async () => {
    setIde([tab(), tab({ id: 'vscode-app-2', label: 'vscode-app-2', title: 'second' })]);
    mount();
    const second = await screen.findByText('second');
    second.focus();
    fireEvent.keyDown(second, { key: 'F3', code: 'F3' });
    expect(screen.queryByLabelText('Chat name')).toBeNull();
    fireEvent.keyDown(second, { key: 'F2', code: 'F2' });
    expect(screen.getByLabelText('Chat name')).toHaveValue('second');
  });

  test('F2 while a rename is open does not reset what was typed', async () => {
    setIde([tab()]);
    mount();
    fireEvent.doubleClick(await screen.findByText('parser fix'));
    const box = screen.getByLabelText('Chat name');
    fireEvent.change(box, { target: { value: 'half typed' } });
    fireEvent.keyDown(box, { key: 'F2', code: 'F2' });
    expect(screen.getByLabelText('Chat name')).toHaveValue('half typed');
  });

  test('F2 outside the tab strip, or with the action unbound, renames nothing', async () => {
    setIde([tab()]);
    mount();
    const composer = await screen.findByLabelText('Message Ginu');
    fireEvent.keyDown(composer, { key: 'F2', code: 'F2' });
    expect(screen.queryByLabelText('Chat name')).toBeNull();
    dispatcher.setBindings({ ...dispatcher.getBindings(), 'ide.rename-tab': null });
    fireEvent.keyDown(screen.getByText('parser fix'), { key: 'F2', code: 'F2' });
    expect(screen.queryByLabelText('Chat name')).toBeNull();
    dispatcher.applyOverrides(undefined);
  });

  test('closing an idle tab just closes it — no stop', async () => {
    setIde([tab(), tab({ id: 'vscode-app-2', label: 'vscode-app-2', title: 'second' })]);
    mount();
    fireEvent.click(await screen.findByRole('button', { name: 'Close second' }));
    expect(mockAct).toHaveBeenCalledWith('ide_close', { tab_id: 'vscode-app-2' }, expect.any(Function));
    expect(screen.queryByText('Stop and close')).toBeNull();
  });

  test('closing a busy tab asks first; stop:true goes only with Stop and close', async () => {
    setIde([tab(), tab({ id: 'vscode-app-2', label: 'vscode-app-2', title: 'second', status: 'running' })]);
    mount();
    fireEvent.click(await screen.findByRole('button', { name: 'Close second' }));
    expect(await screen.findByText('Stop and close')).toBeInTheDocument();
    expect(sent('ide_close')).toHaveLength(0);
    fireEvent.click(screen.getByRole('button', { name: 'Keep working' }));
    expect(sent('ide_close')).toHaveLength(0);
    fireEvent.click(screen.getByRole('button', { name: 'Close second' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Stop and close' }));
    expect(sent('ide_close')).toEqual([['ide_close', { tab_id: 'vscode-app-2', stop: true }, expect.any(Function)]]);
  });

  test('a refused close shows the reason and leaves the tab', async () => {
    setIde([tab(), tab({ id: 'vscode-app-2', label: 'vscode-app-2', title: 'second' })]);
    mockAct.mockImplementation((name: string, _p: unknown, ack?: (...a: unknown[]) => void) => {
      if (name === 'ide_open') ack?.(true, '', { tabs: [{ id: 'vscode-app-1' }] });
      else ack?.(false, 'that chat is mid-turn — stop it to close', null);
    });
    mount();
    fireEvent.click(await screen.findByRole('button', { name: 'Close second' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('mid-turn');
    expect(screen.getByRole('tab', { name: /second/ })).toBeInTheDocument();
  });
});

describe('the model picker', () => {
  const open = async () => {
    fireEvent.click(await screen.findByTestId('ide-model'));
    return screen.findByTestId('ide-model-menu');
  };

  test('the footer names the tab\'s model; Auto shows its last pick', async () => {
    setIde([tab()]);
    const { unmount } = mount();
    expect(await screen.findByTestId('ide-model')).toHaveTextContent('alpha-1');
    unmount();
    setIde([tab({ model: 'auto', auto_pick: { model: 'alpha-2', tier: 'deep', auto_rule: 'deep' } })]);
    mount();
    expect(await screen.findByTestId('ide-model')).toHaveTextContent('Auto · alpha-2');
  });

  test('the menu shows exactly the slice\'s entries, plus Auto — unavailable ones disabled with their reason', async () => {
    setIde([tab()]);
    mount();
    const menu = await open();
    const keys = [...menu.querySelectorAll('[data-option]')].map((e) => e.getAttribute('data-option'));
    expect(keys).toEqual(OPTIONS.map((o) => `${o.platform}/${o.model}/${o.effort}`));
    expect(within(menu).getByRole('menuitemradio', { name: /Auto/ })).toBeInTheDocument();
    const off = menu.querySelector('[data-option="three/gamma-1/"]') as HTMLButtonElement;
    expect(off).toBeDisabled();
    expect(off).toHaveTextContent('no key for three');
    fireEvent.click(off);
    expect(sent('ide_set_model')).toHaveLength(0);
  });

  test('a menu built from a different slice shows that slice — no names of its own', async () => {
    setIde([tab({ model: 'only-one', platform: 'p' })],
      [{ ...OPTIONS[0], platform: 'p', model: 'only-one' }]);
    mount();
    const menu = await open();
    expect([...menu.querySelectorAll('[data-option]')]).toHaveLength(1);
  });

  test('choosing an entry sends ide_set_model with its model, effort and platform', async () => {
    setIde([tab()]);
    mount();
    const menu = await open();
    fireEvent.click(menu.querySelector('[data-option="one/alpha-2/high"]')!);
    expect(mockAct).toHaveBeenCalledWith('ide_set_model',
      { tab_id: 'vscode-app-1', model: 'alpha-2', effort: 'high', platform: 'one' }, expect.any(Function));
  });

  test('Auto is a choice the tab stores: ide_set_model with model auto', async () => {
    setIde([tab()]);
    mount();
    const menu = await open();
    fireEvent.click(within(menu).getByRole('menuitemradio', { name: /Auto/ }));
    expect(mockAct).toHaveBeenCalledWith('ide_set_model', { tab_id: 'vscode-app-1', model: 'auto' }, expect.any(Function));
  });

  test('after the first turn another platform\'s entry becomes New chat on …', async () => {
    setIde([tab({ lines: [{ kind: 'you', text: 'hi' }] })]);
    mount();
    const menu = await open();
    const other = menu.querySelector('[data-option="two/beta-1/"]') as HTMLButtonElement;
    expect(other).toHaveTextContent('New chat on two');
    fireEvent.click(other);
    expect(sent('ide_set_model')).toHaveLength(0);
    expect(mockAct).toHaveBeenCalledWith('ide_new_tab', { folder: FOLDER, model: 'beta-1' }, expect.any(Function));
    // the same platform is still a plain switch
    expect(menu.querySelector('[data-option="one/alpha-2/high"]')).not.toHaveTextContent('New chat');
  });

  test('before the first turn another platform is a plain choice', async () => {
    setIde([tab()]);
    mount();
    const menu = await open();
    expect(menu.querySelector('[data-option="two/beta-1/"]')).not.toHaveTextContent('New chat');
  });

  test('a refused change keeps the menu open and says why', async () => {
    setIde([tab()]);
    mockAct.mockImplementation((name: string, _p: unknown, ack?: (...a: unknown[]) => void) => {
      if (name === 'ide_open') ack?.(true, '', { tabs: [{ id: 'vscode-app-1' }] });
      else ack?.(false, 'beta-1 is unavailable — no key', null);
    });
    mount();
    const menu = await open();
    fireEvent.click(menu.querySelector('[data-option="two/beta-1/"]')!);
    expect(await within(menu).findByRole('alert')).toHaveTextContent('no key');
  });

  test('no model name is hard-coded in the chat screen\'s source', () => {
    const dir = __dirname;
    const NAMES = /\b(haiku|sonnet|opus|fable|claude-|gpt-?\d|gemini|deepseek|codex)\b/i;
    const offenders = readdirSync(dir)
      .filter((f) => /\.(ts|tsx)$/.test(f) && !/\.test\./.test(f))
      .filter((f) => NAMES.test(readFileSync(join(dir, f), 'utf8')));
    expect(offenders).toEqual([]);
  });
});

describe('sub-agent and refusal lines', () => {
  test('a sub-agent line folds its detail away until opened', async () => {
    setIde([tab({ lines: [
      { kind: 'subagent', text: '↳ sub-agent: find the callers of parse()', detail: 'Found 4 callers, all in src/.' },
    ] })]);
    mount();
    const summary = await screen.findByText('↳ sub-agent: find the callers of parse()');
    const details = summary.closest('details')!;
    expect(details).not.toBeNull();
    expect(details.open).toBe(false);
    fireEvent.click(summary);
    details.open = true;
    expect(within(details).getByText('Found 4 callers, all in src/.')).toBeInTheDocument();
  });

  test('a sub-agent line with no detail is one plain line', async () => {
    setIde([tab({ lines: [{ kind: 'subagent', text: '↳ sub-agent: tidy imports' }] })]);
    mount();
    const el = await screen.findByText('↳ sub-agent: tidy imports');
    expect(el.closest('details')).toBeNull();
  });

  test('a refusal line is its own kind, in the engine\'s words', async () => {
    setIde([tab({ lines: [{ kind: 'notice', text: 'sub-agent refused: background sub-agents are not allowed' }] })]);
    mount();
    const el = await screen.findByText('sub-agent refused: background sub-agents are not allowed');
    expect(el).toHaveAttribute('data-kind', 'refusal');
  });
});
