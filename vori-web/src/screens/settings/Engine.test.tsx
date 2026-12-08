/** Engine interactions use a mocked connection; no test changes a live session. */
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { renderWithProviders as render, chooseOption, openDropdown } from '../../testUtils';
import { useMachine, useSettings } from '../../store/slices';
import { useWiredStore } from '../../store/wired';
import { EngineGroup, EngineTable } from './Engine';
import { MemoryRouter } from 'react-router-dom';

const mockAct = vi.fn();
const mockQuery = vi.fn();

vi.mock('../../connection/connection', () => ({
  connection: {
    act: (...args: unknown[]) => mockAct(...args),
    query: (...args: unknown[]) => mockQuery(...args),
  },
}));

const model = (id: string, tier: string, label = '') => ({ id, label, tier, description: '', default: false });
const CLAUDE_CATALOG = {
  platform: 'claude', source: 'registry' as const, authoritative: false, at: null, error: null,
  models: [model('haiku', 'light'), model('sonnet', 'standard'), model('opus', 'deep'), model('fable', 'apex')],
};
const CODEX_CATALOG = {
  platform: 'codex', source: 'cli' as const, authoritative: true, at: 1, error: null,
  models: [model('gpt-6-luna', 'light'), model('gpt-6.1-sol', 'standard', 'GPT-6.1-Sol'),
    model('gpt-6.1-astra', 'deep', 'GPT-6.1-Astra'), model('gpt-oss-120b', 'other')],
};

function engineSlice(overrides: Partial<ReturnType<typeof useSettings.getState>['data']['engine']> = {}) {
  return {
    platform: 'claude',
    platforms: ['claude'],
    rows: {
      light: { alias: null, pinned: false, source: 'default' as const },
      standard: { alias: null, pinned: false, source: 'default' as const },
      deep: { alias: null, pinned: false, source: 'default' as const },
    },
    cli_version: '',
    mapped_at: null,
    mapping: { state: 'never' as const, note: null, at: null },
    catalogs: { claude: CLAUDE_CATALOG, codex: CODEX_CATALOG },
    worker: {
      override: false,
      tiers: { light: '', standard: '', deep: '' },
      resolved: {
        light: { platform: 'claude', fallback: null },
        standard: { platform: 'claude', fallback: null },
        deep: { platform: 'claude', fallback: null },
      },
      inherits_from: 'claude',
    },
    ...overrides,
  };
}

const BASE_SETTINGS = useSettings.getState().data;
const BASE_MACHINE = useMachine.getState().data;

beforeEach(() => {
  useWiredStore.getState().setFromHello(
    { settings: 1 }, ['set_engine_row', 'set_engine_platform'], [], undefined, [],
  );
  mockAct.mockReset();
  mockAct.mockImplementation((_name: string, _params: unknown, cb?: (ok: boolean, why: string, data: unknown) => void) => cb?.(true, '', {}));
  mockQuery.mockReset();
  mockQuery.mockRejectedValue(new Error('not connected'));
});

afterEach(() => {
  vi.restoreAllMocks();
  delete (window as unknown as { __TAURI__?: unknown }).__TAURI__;
  useSettings.getState().apply(BASE_SETTINGS, -1);
  useMachine.getState().apply(BASE_MACHINE, -1);
});

describe('EngineGroup — engine table', () => {
  test('stored unusable platform reports the fallback beside the effective selection', () => {
    useSettings.getState().apply({ ...BASE_SETTINGS, engine: engineSlice({
      platform: 'claude', stored_platform: 'codex',
      fallback: "codex streaming bridge is not implemented — falling back to 'claude'",
    }) }, 1);
    render(<MemoryRouter><EngineTable /></MemoryRouter>);
    expect(screen.getByRole('status')).toHaveTextContent(/bridge.*falling back/);
    expect(screen.getByRole('combobox', { name: 'platform' })).toHaveAttribute('data-value', 'claude');
  });
  test('a live engine switch shows a notice until the conversation has moved', () => {
    useSettings.getState().apply({ ...BASE_SETTINGS, engine: engineSlice({
      platform: 'codex', platforms: ['claude', 'codex'],
      switching: { from: 'claude', to: 'codex' },
    }) }, 1);
    const { unmount } = render(<MemoryRouter><EngineTable /></MemoryRouter>);
    expect(screen.getByTestId('engine-switch-banner')).toHaveTextContent(/switching to codex.*at the next pause/i);
    unmount();
    useSettings.getState().apply({ ...BASE_SETTINGS, engine: engineSlice({
      platform: 'codex', platforms: ['claude', 'codex'], switching: null,
    }) }, 2);
    render(<MemoryRouter><EngineTable /></MemoryRouter>);
    expect(screen.queryByTestId('engine-switch-banner')).toBeNull();
  });
  test('four tabs expose one panel at a time and keep diagnostics free of static config rows', () => {
    useSettings.getState().apply({ ...BASE_SETTINGS, engine: engineSlice() }, 1);
    render(<MemoryRouter initialEntries={['/settings/engine']}><EngineGroup /></MemoryRouter>);
    expect(screen.getAllByRole('tab').map((el) => el.textContent)).toEqual(['CLI', 'Workers', 'Rules', 'Diagnostics']);
    expect(screen.getByRole('tabpanel', { name: 'CLI' })).toBeVisible();
    fireEvent.click(screen.getByRole('tab', { name: 'Diagnostics' }));
    expect(screen.getAllByRole('tabpanel')).toHaveLength(1);
    expect(screen.getByRole('heading', { name: 'Session' })).toBeVisible();
    expect(screen.queryByText('Context reset')).toBeNull();
    expect(screen.queryByText('VORI_KEEPWARM')).toBeNull();
    expect(screen.queryByText('80,000 tokens')).toBeNull();
    expect(document.getElementById('engine-panel-CLI')).not.toBeVisible();
  });

  test('Workers distinguishes the session and worker model overrides', () => {
    useSettings.getState().apply({ ...BASE_SETTINGS, engine: engineSlice(), model: 'opus', worker_model: 'sonnet' }, 1);
    render(<MemoryRouter initialEntries={['/settings/engine']}><EngineGroup /></MemoryRouter>);
    fireEvent.click(screen.getByRole('tab', { name: 'Workers' }));
    const panel = within(screen.getByRole('tabpanel', { name: 'Workers' }));
    expect(panel.getByText('at once')).toBeVisible();
    expect(panel.getByText('sonnet').parentElement).toHaveTextContent('VORI_WORKER_MODEL');
    expect(panel.getByText('opus').parentElement).toHaveTextContent('VORI_MODEL');
  });

  test('Worker engine reads as inheritance by default, not a copy of the CLI platform', () => {
    useSettings.getState().apply({ ...BASE_SETTINGS, engine: engineSlice({
      availability: [{ id: 'claude', label: 'Claude Code', installed: true, auth: 'authenticated', version: '2.0.1' }],
    }) }, 1);
    render(<MemoryRouter initialEntries={['/settings/engine']}><EngineGroup /></MemoryRouter>);
    fireEvent.click(screen.getByRole('tab', { name: 'Workers' }));
    const panel = within(screen.getByRole('tabpanel', { name: 'Workers' }));
    expect(panel.getByText(/every task runs on Claude Code, same as the CLI above/)).toBeVisible();
    expect(panel.getByRole('switch', { name: /customize worker engine per tier/ })).toHaveAttribute('aria-checked', 'false');
    // the per-tier rows stay hidden until the switch is on
    expect(panel.queryByRole('combobox', { name: /standard/i })).not.toBeInTheDocument();
  });

  test('flipping the Worker engine switch calls set_worker_engine_override', () => {
    useWiredStore.getState().setFromHello(
      { settings: 1 }, ['set_engine_row', 'set_engine_platform', 'set_worker_engine_override'], [], undefined, [],
    );
    useSettings.getState().apply({ ...BASE_SETTINGS, engine: engineSlice() }, 1);
    render(<MemoryRouter initialEntries={['/settings/engine']}><EngineGroup /></MemoryRouter>);
    fireEvent.click(screen.getByRole('tab', { name: 'Workers' }));
    const panel = within(screen.getByRole('tabpanel', { name: 'Workers' }));
    fireEvent.click(panel.getByRole('switch', { name: /customize worker engine per tier/ }));
    expect(mockAct).toHaveBeenCalledWith('set_worker_engine_override', { override: true }, expect.any(Function));
  });

  test('once overridden, a per-tier row sends set_worker_engine_row and shows the resolved fallback', () => {
    useWiredStore.getState().setFromHello(
      { settings: 1 }, ['set_engine_row', 'set_engine_platform', 'set_worker_engine_row'], [], undefined, [],
    );
    useSettings.getState().apply({ ...BASE_SETTINGS, engine: engineSlice({
      platforms: ['claude', 'codex'],
      availability: [
        { id: 'claude', label: 'Claude Code', installed: true, auth: 'authenticated', version: '2.0.1' },
        { id: 'codex', label: 'Codex CLI', installed: true, auth: 'authenticated', version: '0.154.0' },
      ],
      worker: {
        override: true,
        tiers: { light: '', standard: 'codex', deep: '' },
        resolved: {
          light: { platform: 'claude', fallback: null },
          standard: { platform: 'claude', fallback: "codex streaming bridge is not implemented — falling back to 'claude'" },
          deep: { platform: 'claude', fallback: null },
        },
        inherits_from: 'claude',
      },
    }) }, 1);
    render(<MemoryRouter initialEntries={['/settings/engine']}><EngineGroup /></MemoryRouter>);
    fireEvent.click(screen.getByRole('tab', { name: 'Workers' }));
    const panel = within(screen.getByRole('tabpanel', { name: 'Workers' }));
    const standardRow = panel.getByRole('combobox', { name: 'standard' });
    expect(standardRow).toHaveAttribute('data-value', 'codex');
    expect(panel.getByText(/falling back to 'claude'/)).toBeVisible();
    chooseOption(panel.getByRole('combobox', { name: 'light' }), 'codex');
    expect(mockAct).toHaveBeenCalledWith('set_worker_engine_row', { tier: 'light', platform: 'codex' }, expect.any(Function));
  });

  test('a settings broadcast landing mid-page keeps every row in place', () => {
    useSettings.getState().apply({ ...BASE_SETTINGS, engine: engineSlice() }, 1);
    render(<MemoryRouter initialEntries={['/settings/engine']}><EngineGroup /></MemoryRouter>);
    act(() => {
      useSettings.getState().apply({ ...BASE_SETTINGS, engine: engineSlice({
        availability: [{ id: 'claude', label: 'Claude Code', installed: true, auth: 'authenticated', version: '2.0.1' }],
      }) }, 2);
    });
    expect(screen.getByText('signed in')).toBeVisible();
    expect(screen.getAllByRole('combobox', { name: / model$/ })).toHaveLength(3);
    expect(mockAct).not.toHaveBeenCalledWith('set_engine_row', expect.anything(), expect.anything());
  });

  test('the sign-in button appears only on the CLI that is complaining', () => {
    useWiredStore.getState().setFromHello(
      { settings: 1 },
      ['set_engine_row', 'set_engine_platform', 'cli_login'], [], undefined, [],
    );
    useSettings.getState().apply({ ...BASE_SETTINGS, engine: engineSlice({
      platforms: ['claude', 'codex'],
      availability: [
        { id: 'claude', label: 'Claude Code', installed: true, auth: 'unauthenticated', version: '2.1.261', login: 'claude auth login' },
        { id: 'codex', label: 'Codex CLI', installed: true, auth: 'authenticated', version: '0.154.0', login: 'codex login' },
      ],
    }) }, 1);
    render(<MemoryRouter><EngineTable /></MemoryRouter>);
    // one button, not two: offering "sign in" beside a CLI that IS signed
    // in invites signing out of a working session by accident
    const buttons = screen.getAllByRole('button', { name: 'sign in' });
    expect(buttons).toHaveLength(1);
    fireEvent.click(buttons[0]);
    expect(mockAct).toHaveBeenCalledWith('cli_login', { platform: 'claude' }, expect.any(Function));
    // the ack's words are the instruction — the component invents none
    act(() => { mockAct.mock.calls.at(-1)![2](true, 'signing in to claude in a new shell'); });
    expect(screen.getByText('signing in to claude in a new shell')).toBeVisible();
  });

  test('a backend with no cli_login shows the state without a dead button', () => {
    useSettings.getState().apply({ ...BASE_SETTINGS, engine: engineSlice({
      availability: [
        { id: 'claude', label: 'Claude Code', installed: true, auth: 'unauthenticated', version: '2.1.261' },
      ],
    }) }, 1);
    render(<MemoryRouter><EngineTable /></MemoryRouter>);
    expect(screen.getByText('sign in required')).toBeVisible();
    expect(screen.queryByRole('button', { name: 'sign in' })).not.toBeInTheDocument();
  });

  test('every control keeps its place in the keyboard tab order', () => {
    useSettings.getState().apply({ ...BASE_SETTINGS, engine: engineSlice() }, 1);
    render(<MemoryRouter initialEntries={['/settings/engine']}><EngineGroup /></MemoryRouter>);
    const controls = [
      ...screen.getAllByRole('button'), ...screen.getAllByRole('combobox'),
    ];
    expect(controls.length).toBeGreaterThan(3);
    for (const control of controls) {
      expect(control).not.toHaveAttribute('tabindex', '-1');
      expect(control.closest('[hidden]')).toBeNull();
    }
  });

  test('one-model platforms explain the limitation and collapse duplicate defaults', () => {
    useSettings.getState().apply({ ...BASE_SETTINGS, engine: engineSlice({
      platform: 'codex', platforms: ['claude', 'codex'],
      platform_models: { codex: { single_model: 'gpt-5.3-codex', apex: 'gpt-5.3-codex' } },
    }) }, 1);
    render(<MemoryRouter><EngineTable /></MemoryRouter>);
    expect(screen.getByText(/Tier choice does not change the model or reasoning effort/)).toBeInTheDocument();
    expect(screen.queryByText('apex')).not.toBeInTheDocument();
    expect(screen.queryByRole('combobox', { name: 'light model' })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'customize tier models' }));
    expect(screen.getAllByRole('combobox', { name: / model$/ })).toHaveLength(3);
  });

  test('an unpinned row follows the recommendation, muted, and picking "recommended" sends a blank', () => {
    useSettings.getState().apply({ ...BASE_SETTINGS, engine: engineSlice({
      rows: { light: { alias: 'custom', pinned: true, source: 'user', default_model: 'haiku' } },
    }) }, 1);
    render(<MemoryRouter><EngineTable /></MemoryRouter>);
    const select = screen.getByRole('combobox', { name: 'light model' });
    expect(select).toHaveAttribute('data-value', 'custom');
    expect(openDropdown(select).getByRole('option', { name: 'recommended — haiku' })).toBeInTheDocument();
    chooseOption(select, '');
    expect(mockAct).toHaveBeenCalledWith('set_engine_row', { tier: 'light', alias: '' }, expect.any(Function));
    act(() => {
      useSettings.getState().apply({ ...BASE_SETTINGS, engine: engineSlice({
        rows: { light: { alias: null, pinned: false, source: 'default', default_model: 'haiku' } },
      }) }, 2);
    });
    expect(screen.getByRole('combobox', { name: 'light model' })).toHaveAttribute('data-value', '');
    expect(screen.getByRole('combobox', { name: 'light model' })).toHaveClass('text-fg-muted');
  });

  test('Codex stays visible with the missing bridge reason and cannot be selected', () => {
    useSettings.getState().apply({ ...BASE_SETTINGS, engine: engineSlice({
      platforms: ['claude', 'codex'],
      platform_reasons: { claude: null, codex: 'codex streaming bridge is not implemented' },
    }) }, 1);
    render(<MemoryRouter><EngineTable /></MemoryRouter>);
    expect(openDropdown(screen.getByRole('combobox', { name: 'platform' })).getByRole('option', { name: /codex.*streaming bridge/ }))
      .toHaveAttribute('aria-disabled', 'true');
    expect(screen.getByRole('combobox', { name: 'platform' })).toHaveAttribute('data-value', 'claude');
  });

  test('rows render from the slice, every model offered, grouped by tier', () => {
    useSettings.getState().apply(
      { ...BASE_SETTINGS, engine: engineSlice({
        rows: {
          light: { alias: null, pinned: false, source: 'default', default_model: 'haiku' },
          standard: { alias: 'sonnet', pinned: true, source: 'user', default_model: 'sonnet' },
          deep: { alias: null, pinned: false, source: 'default', default_model: 'opus' },
        },
      }) },
      1,
    );
    render(<MemoryRouter><EngineTable /></MemoryRouter>);
    expect(screen.getByText('light')).toBeInTheDocument();
    const standard = screen.getByRole('combobox', { name: 'standard model' });
    expect(standard).toHaveAttribute('data-value', 'sonnet');
    expect(screen.getByText('pinned')).toBeInTheDocument();
    expect(screen.getAllByRole('button', { name: 'unpin' })).toHaveLength(1);
    // the escalation row: a separate, non-editable line naming apex → fable
    expect(screen.getByText('apex')).toBeInTheDocument();
    // every tier's dropdown offers the whole list, not just its own tier
    const deep = screen.getByRole('combobox', { name: 'deep model' });
    expect(openDropdown(deep).getAllByRole('option').map((o) => o.textContent))
      .toEqual(['recommended — opus', 'haiku', 'sonnet', 'opus', 'fable']);
    expect(screen.getByRole('listbox').querySelectorAll('[role="presentation"]')).toHaveLength(4);
  });

  test('picking a model pins it; unpin sends a blank; the pin shows once the slice says so', () => {
    useSettings.getState().apply({ ...BASE_SETTINGS, engine: engineSlice() }, 1);
    render(<MemoryRouter><EngineTable /></MemoryRouter>);
    chooseOption(screen.getByRole('combobox', { name: 'light model' }), 'sonnet');
    expect(mockAct).toHaveBeenCalledWith('set_engine_row', { tier: 'light', alias: 'sonnet' }, expect.any(Function));
    // the component never sets `pinned` itself — the server broadcasts it
    expect(screen.queryByRole('img', { name: 'pinned' })).not.toBeInTheDocument();
    act(() => {
      useSettings.getState().apply({ ...BASE_SETTINGS, engine: engineSlice({
        rows: {
          light: { alias: 'sonnet', pinned: true, source: 'user' },
          standard: { alias: null, pinned: false, source: 'default' },
          deep: { alias: null, pinned: false, source: 'default' },
        },
      }) }, 2);
    });
    expect(screen.getByRole('img', { name: 'pinned' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'unpin' }));
    expect(mockAct).toHaveBeenLastCalledWith('set_engine_row', { tier: 'light', alias: '' }, expect.any(Function));
  });

  test('a pricier pick still saves and renders the warning inline', () => {
    useSettings.getState().apply({ ...BASE_SETTINGS, engine: engineSlice() }, 1);
    render(<MemoryRouter><EngineTable /></MemoryRouter>);
    mockAct.mockImplementation(
      (_act: string, _p: unknown, cb?: (ok: boolean, why: string, data: unknown) => void) =>
        cb?.(true, '', { warning: "'opus' costs more than light's default ('haiku') — applied anyway" }),
    );
    chooseOption(screen.getByRole('combobox', { name: 'light model' }), 'opus');
    expect(mockAct).toHaveBeenCalledWith('set_engine_row', { tier: 'light', alias: 'opus' }, expect.any(Function));
    expect(screen.getByText(/costs more than light's default/)).toBeInTheDocument();
  });

  test('a save a /model choice outranks says so, as a notice not an error', () => {
    useSettings.getState().apply({ ...BASE_SETTINGS, engine: engineSlice() }, 1);
    render(<MemoryRouter><EngineTable /></MemoryRouter>);
    mockAct.mockImplementation(
      (_act: string, _p: unknown, cb?: (ok: boolean, why: string, data: unknown) => void) =>
        cb?.(true, '', { notice: 'saved — applies from the next session (this session is on haiku by request)' }),
    );
    chooseOption(screen.getByRole('combobox', { name: 'light model' }), 'opus');
    expect(screen.getByText(/applies from the next session/)).toBeInTheDocument();
  });

  test('the conversation row names what it runs and pins like a tier', () => {
    useSettings.getState().apply({ ...BASE_SETTINGS, engine: engineSlice({
      platform: 'codex', platforms: ['claude', 'codex'],
      availability: [{ id: 'codex', label: 'Codex CLI', installed: true, auth: 'authenticated', version: '0.161.0' }],
      rows: {
        conversation: { alias: null, pinned: false, source: 'default', default_model: 'gpt-6.1-astra' },
        light: { alias: null, pinned: false, source: 'default' },
        standard: { alias: null, pinned: false, source: 'default' },
        deep: { alias: null, pinned: false, source: 'default' },
      },
    }) }, 1);
    render(<MemoryRouter><EngineTable /></MemoryRouter>);
    expect(screen.getByText('runs the voice conversation')).toBeInTheDocument();
    const select = screen.getByRole('combobox', { name: 'conversation model' });
    expect(openDropdown(select).getByRole('option', { name: 'gpt-6.1-sol' })).toBeInTheDocument();
    expect(openDropdown(select).getByRole('option', { name: 'gpt-oss-120b' })).toBeInTheDocument();
    chooseOption(select, 'gpt-6.1-sol');
    expect(mockAct).toHaveBeenCalledWith('set_engine_row', { tier: 'conversation', alias: 'gpt-6.1-sol' }, expect.any(Function));
    expect(screen.getByText("4 models from Codex CLI's own list, checked", { exact: false })).toBeInTheDocument();
  });

  test('a pinned model the CLI no longer offers says what runs instead, and the pin stays', () => {
    useSettings.getState().apply({ ...BASE_SETTINGS, engine: engineSlice({
      platform: 'codex', platforms: ['claude', 'codex'],
      rows: {
        conversation: { alias: 'gpt-6-sol', pinned: true, source: 'user', default_model: 'gpt-6.1-astra',
          model: 'gpt-6.1-astra', missing: true },
        light: { alias: null, pinned: false, source: 'default' },
        standard: { alias: null, pinned: false, source: 'default' },
        deep: { alias: null, pinned: false, source: 'default' },
      },
    }) }, 1);
    render(<MemoryRouter><EngineTable /></MemoryRouter>);
    expect(screen.getByRole('alert')).toHaveTextContent(/no longer offers gpt-6-sol\. Running gpt-6\.1-astra/);
    const select = screen.getByRole('combobox', { name: 'conversation model' });
    expect(select).toHaveAttribute('data-value', 'gpt-6-sol');
    expect(openDropdown(select).getByRole('option', { name: 'gpt-6-sol (no longer offered)' })).toBeInTheDocument();
    expect(screen.getByRole('img', { name: 'pinned' })).toBeInTheDocument();
  });

  test('a failed listing shows its reason beside the list it kept', () => {
    useSettings.getState().apply({ ...BASE_SETTINGS, engine: engineSlice({
      platform: 'codex', platforms: ['claude', 'codex'],
      catalogs: { codex: { ...CODEX_CATALOG, error: "couldn't list codex's models (not signed in)" } },
    }) }, 1);
    render(<MemoryRouter><EngineTable /></MemoryRouter>);
    expect(screen.getByText(/not signed in/)).toBeInTheDocument();
    expect(openDropdown(screen.getByRole('combobox', { name: 'light model' })).getAllByRole('option')).toHaveLength(5);
  });

  test('an older backend serving no engine key renders NotWired, not an empty table', () => {
    const { engine: _drop, ...withoutEngine } = BASE_SETTINGS;
    useSettings.getState().apply(withoutEngine as typeof BASE_SETTINGS, 1);
    render(<MemoryRouter><EngineTable /></MemoryRouter>);

    expect(screen.getByText(/the engine table.*not wired/i)).toBeInTheDocument();
    expect(screen.queryByText('light')).not.toBeInTheDocument();
  });
});

describe('EngineGroup — the auto-mapping fallback (tasks.md §1.4)', () => {
  beforeEach(() => {
    useWiredStore.getState().setFromHello(
      { settings: 1 },
      ['set_engine_row', 'set_engine_platform', 'engine_remap'], [], undefined, [],
    );
  });

  test('opening the page asks whether the CLI has moved on — never forcing a pass', () => {
    useSettings.getState().apply({ ...BASE_SETTINGS, engine: engineSlice() }, 1);
    render(<MemoryRouter><EngineTable /></MemoryRouter>);

    expect(mockAct).toHaveBeenCalledWith('engine_remap', {});
  });

  test('refresh forces a pass, and says so while one is running', () => {
    useSettings.getState().apply({ ...BASE_SETTINGS, engine: engineSlice() }, 1);
    render(<MemoryRouter><EngineTable /></MemoryRouter>);

    fireEvent.click(screen.getByRole('button', { name: 'refresh' }));
    expect(mockAct).toHaveBeenCalledWith('engine_remap', { force: true }, expect.any(Function));

    act(() => {
      useSettings.getState().apply(
        { ...BASE_SETTINGS, engine: engineSlice({
          mapping: { state: 'running', note: null, at: 1 },
        }) },
        2,
      );
    });
    expect(screen.getByRole('button', { name: 'refresh' })).toBeDisabled();
  });

  test('a failed pass puts its line on the page', () => {
    useSettings.getState().apply(
      { ...BASE_SETTINGS, engine: engineSlice({
        mapping: {
          state: 'failed',
          note: "couldn't ask the CLI for its version — the previous mapping stands, untouched",
          at: 1,
        },
      }) },
      1,
    );
    render(<MemoryRouter><EngineTable /></MemoryRouter>);

    expect(screen.getByText(/the previous mapping stands/)).toBeInTheDocument();
  });

  test('a backend with no auto-mapper leaves the button unwired and shows no line', () => {
    useWiredStore.setState({ acts: new Set(['set_engine_row', 'set_engine_platform']) });
    const { mapping: _drop, ...withoutMapping } = engineSlice();
    useSettings.getState().apply(
      { ...BASE_SETTINGS, engine: withoutMapping as ReturnType<typeof engineSlice> },
      1,
    );
    render(<MemoryRouter><EngineTable /></MemoryRouter>);

    expect(screen.getByRole('button', { name: 'refresh' })).toBeDisabled();
    expect(mockAct).not.toHaveBeenCalledWith('engine_remap', {});
    expect(screen.getByText('never mapped')).toBeInTheDocument();
  });
});


describe('Engine redesign — editing and navigation', () => {
  const group = () => render(<MemoryRouter initialEntries={['/settings/engine']}><EngineGroup /></MemoryRouter>);
  const seed = (overrides: Parameters<typeof engineSlice>[0] = {}) => useSettings.getState().apply({ ...BASE_SETTINGS, engine: engineSlice(overrides) }, 1);

  test('keyboard tab navigation keeps the rows and does not repeat discovery', () => {
    useWiredStore.setState({ acts: new Set(['set_engine_row', 'engine_remap', 'refresh_engine_status']) });
    seed(); group();
    const cli = screen.getByRole('tab', { name: 'CLI' });
    fireEvent.keyDown(cli, { key: 'ArrowRight' });
    expect(screen.getByRole('tab', { name: 'Workers' })).toHaveFocus();
    fireEvent.keyDown(screen.getByRole('tab', { name: 'Workers' }), { key: 'End' });
    expect(screen.getByRole('tab', { name: 'Diagnostics' })).toHaveFocus();
    fireEvent.keyDown(screen.getByRole('tab', { name: 'Diagnostics' }), { key: 'Home' });
    expect(screen.getAllByRole('combobox', { name: / model$/ })).toHaveLength(3);
    expect(mockAct.mock.calls.filter(([name]) => name === 'engine_remap')).toHaveLength(1);
    expect(mockAct.mock.calls.filter(([name]) => name === 'refresh_engine_status')).toHaveLength(1);
  });

  test('a refused pick shows the reason inline', () => {
    seed(); group();
    mockAct.mockImplementation((_name, _params, cb) => cb?.(false, "codex doesn't offer 'x'", {}));
    chooseOption(screen.getByRole('combobox', { name: 'light model' }), 'opus');
    expect(screen.getByRole('alert')).toHaveTextContent("doesn't offer");
  });

  test('reasoning writes only effort; clearing it restores the backend default', () => {
    seed({ platform: 'codex', effort_choices: { codex: ['low', 'high', 'max'] }, rows: {
      light: { alias: 'gpt-6-luna', pinned: true, source: 'user', default_effort: 'low', effort: 'high' },
    } });
    group();
    const effort = screen.getByRole('combobox', { name: 'light reasoning effort' });
    expect(effort).toHaveAttribute('data-value', 'high');
    chooseOption(effort, 'max');
    expect(mockAct).toHaveBeenLastCalledWith('set_engine_row', { tier: 'light', effort: 'max' }, expect.any(Function));
    chooseOption(effort, '');
    expect(mockAct).toHaveBeenLastCalledWith('set_engine_row', { tier: 'light', effort: '' }, expect.any(Function));
    expect(screen.getByRole('combobox', { name: 'light model' })).toHaveAttribute('data-value', 'gpt-6-luna');
    expect(screen.getByRole('img', { name: 'pinned' })).toBeVisible();
  });

  test('unsupported reasoning stays absent and unsupported writes stay disabled', () => {
    seed(); group();
    expect(screen.queryByRole('combobox', { name: /reasoning/ })).not.toBeInTheDocument();
    act(() => { useWiredStore.setState({ acts: new Set() }); });
    for (const select of screen.getAllByRole('combobox', { name: / model$/ })) expect(select).toBeDisabled();
  });

  test('platform selection sends an ID, and a refusal leaves the effective choice visible', () => {
    seed({ platforms: ['claude', 'codex'], availability: [
      { id: 'codex', label: 'Codex CLI', installed: true, auth: 'authenticated', version: '1' },
    ] }); group();
    mockAct.mockImplementation((_name, _params, cb) => cb?.(false, 'cannot switch now', {}));
    chooseOption(screen.getByRole('combobox', { name: 'platform' }), 'codex');
    expect(mockAct).toHaveBeenCalledWith('set_engine_platform', { platform: 'codex' }, expect.any(Function));
    expect(screen.getByRole('combobox', { name: 'platform' })).toHaveAttribute('data-value', 'claude');
    expect(screen.getByRole('alert')).toHaveTextContent('cannot switch now');
  });

  test('worker limit respects min and max and sends the next value', () => {
    useWiredStore.setState({ acts: new Set(['set_worker_cap']) });
    useSettings.getState().apply({ ...BASE_SETTINGS, worker_cap: { current: 1, default: 4, min: 1, max: 8 } }, 1);
    group(); fireEvent.click(screen.getByRole('tab', { name: 'Workers' }));
    expect(screen.getByRole('button', { name: 'Decrease worker limit' })).toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: 'Increase worker limit' }));
    expect(mockAct).toHaveBeenCalledWith('set_worker_cap', { value: 2 }, expect.any(Function));
    act(() => { useSettings.getState().apply({ ...BASE_SETTINGS, worker_cap: { current: 8, default: 4, min: 1, max: 8 } }, 2); });
    expect(screen.getByRole('button', { name: 'Increase worker limit' })).toBeDisabled();
    expect(screen.getByRole('alert')).toHaveTextContent('Above the default');
  });
});

describe('Runtime — the Session section (row 5.15)', () => {
  function fakeShell(overrides: { attached_external?: boolean } = {}) {
    const invoke = vi.fn((cmd: string) => {
      if (cmd === 'first_run_state') return Promise.resolve({ attached_external: overrides.attached_external ?? false });
      if (cmd === 'session_log_tail') return Promise.resolve(['shell-tail-line']);
      return Promise.resolve(undefined);
    });
    (window as unknown as { __TAURI__?: unknown }).__TAURI__ = {
      core: { invoke }, event: { listen: vi.fn(), emit: vi.fn() },
    };
    return invoke;
  }

  const openRuntime = () => {
    render(<MemoryRouter initialEntries={['/settings/engine']}><EngineGroup /></MemoryRouter>);
    fireEvent.click(screen.getByRole('tab', { name: 'Diagnostics' }));
  };

  test('in a browser tab, restart session has nowhere to go and does not render', () => {
    openRuntime();
    expect(screen.queryByRole('button', { name: 'restart session' })).not.toBeInTheDocument();
    // Show log still works over the socket alone — no shell required.
    expect(screen.getByRole('button', { name: 'show log' })).toBeInTheDocument();
  });

  test('in the shell, restart session calls invoke("restart_session")', async () => {
    const invoke = fakeShell();
    openRuntime();
    fireEvent.click(await screen.findByRole('button', { name: 'restart session' }));
    await waitFor(() => expect(invoke).toHaveBeenCalledWith('restart_session'));
  });

  test('a session started from a terminal shows the notice and disables restart', async () => {
    fakeShell({ attached_external: true });
    openRuntime();
    expect(await screen.findByText(/started from a terminal/)).toBeVisible();
    expect(screen.getByRole('button', { name: 'restart session' })).toBeDisabled();
  });

  test('show log reads session.log over the socket and opens the scratchpad', async () => {
    mockQuery.mockResolvedValue({ lines: ['first-log-line', 'second-log-line'], missing: false });
    openRuntime();
    fireEvent.click(screen.getByRole('button', { name: 'show log' }));
    // Presence, not visibility: a scratchpad opened right after another
    // one in the same test file lands mid enter-transition (opacity
    // animates in over --dur-enter), which `toBeVisible()` reads as
    // hidden even though the content genuinely arrived.
    expect(await screen.findByText('session.log')).toBeInTheDocument();
    expect(screen.getByText(/first-log-line/)).toBeInTheDocument();
    expect(mockQuery).toHaveBeenCalledWith('session.log', { lines: 200 });
  });

  test('show log falls back to the shell once the socket refuses', async () => {
    fakeShell();
    mockQuery.mockRejectedValue(new Error('not connected'));
    openRuntime();
    fireEvent.click(screen.getByRole('button', { name: 'show log' }));
    expect(await screen.findByText(/shell-tail-line/)).toBeInTheDocument();
  });
});

describe('Runtime — Engine on this machine (platform-independence T1.9)', () => {
  const openRuntime = () => {
    render(<MemoryRouter initialEntries={['/settings/engine']}><EngineGroup /></MemoryRouter>);
    fireEvent.click(screen.getByRole('tab', { name: 'Diagnostics' }));
  };

  test('an older backend that never sends the roles key at all reads as not reported, not a crash', () => {
    // `machine` here is exactly what an older backend's `MachineSlice`
    // looks like: no `roles` field whatsoever, not an empty object — the
    // old-backend rule this project's CLAUDE.md names, proven at the
    // component boundary rather than assumed from the type alone.
    const { roles: _roles, ...withoutRoles } = BASE_MACHINE;
    act(() => { useMachine.getState().apply(withoutRoles as typeof BASE_MACHINE, 1); });
    openRuntime();
    expect(screen.getByText('Not reported by this backend.')).toBeInTheDocument();
  });

  test('a Mac session names all seven roles with their measured pass against budget', () => {
    act(() => { useMachine.getState().apply({
      ...BASE_MACHINE,
      roles: {
        stt: { backend: 'mlx_whisper', device: 'apple', measured_s: 0.37, budget_s: 0.7, met: true },
        tts: { backend: 'kokoro_torch', device: 'cpu', measured_s: 1.4, budget_s: 1.2, met: false },
        vad: { backend: 'silero_torch', device: 'cpu', measured_s: 0.004, budget_s: 0.01, met: true },
        turn: { backend: 'smartturn_onnx', device: 'cpu', measured_s: 0.012, budget_s: 0.05, met: true },
        addressing: { backend: 'mlx_lm', device: 'apple', measured_s: 0.13, budget_s: 0.25, met: true },
        fingerprint: { backend: 'resemblyzer', device: 'cpu', measured_s: 0.02, budget_s: 0.15, met: true },
        embedding: { backend: 'minilm_torch', device: 'cpu' },
      },
    }, 1); });
    openRuntime();
    for (const label of ['Speech recognition', 'Voice', 'Speech detection', 'End-of-turn detection', 'Address detection', 'Voice match', 'Memory search']) {
      expect(screen.getByText(label)).toBeInTheDocument();
    }
    expect(screen.getByText(/mlx_whisper/)).toBeInTheDocument();
    expect(screen.getByText(/missed/)).toBeInTheDocument();
    // embedding has no budget and prints no measured/missed verdict, same as the report's own JSON
    const embedding = screen.getByRole('rowheader', { name: 'Memory search' }).closest('[role="row"]') as HTMLElement;
    expect(within(embedding).getByText('minilm_torch')).toBeInTheDocument();
    expect(within(embedding).getByText('cpu')).toBeInTheDocument();
    // the table names each fact in plain words and keeps health in its own last column
    expect(screen.getAllByRole('columnheader', { name: /Part|What runs it|Where it runs|Speed vs budget|Health/ }).map((h) => h.textContent).slice(0, 5))
      .toEqual(['Part', 'What runs it', 'Where it runs', 'Speed vs budget', 'Health']);
    const cells = within(embedding).getAllByRole('cell');
    expect(within(cells[cells.length - 1]).getByText('not checked')).toBeInTheDocument();
    // health is derived only from `met`: 5 met, 1 missed, embedding made no claim
    expect(screen.getAllByText('healthy')).toHaveLength(5);
    expect(screen.getAllByText('not healthy')).toHaveLength(1);
    expect(screen.getAllByText('not checked').length).toBeGreaterThanOrEqual(1);
  });

  test('a GPU speech backend names its graphics card; a fallback says what it tried (W15/W16)', () => {
    act(() => { useMachine.getState().apply({
      ...BASE_MACHINE,
      roles: { stt: { backend: 'whisper_dml', device: 'gpu', adapter: 'NVIDIA T4',
                      measured_s: 0.3, budget_s: 0.7, met: true } },
    }, 1); });
    openRuntime();
    expect(screen.getByText('whisper_dml')).toBeInTheDocument();
    expect(screen.getByText('gpu · NVIDIA T4')).toBeInTheDocument();

    act(() => { useMachine.getState().apply({
      ...BASE_MACHINE,
      roles: { stt: { backend: 'ct2', device: 'cpu', tried_gpu: 'whisper_dml: warm-up timed out after 10 s',
                      measured_s: 0.9, budget_s: 0.7, met: false } },
    }, 2); });
    expect(screen.getByText('ct2')).toBeInTheDocument();
    expect(screen.getByText('cpu')).toBeInTheDocument();
    expect(screen.getByText('tried whisper_dml: warm-up timed out after 10 s')).toBeInTheDocument();
  });

  test('VORI_BACKENDS=addressing=none renders addressing unavailable and writes nothing', () => {
    act(() => { useMachine.getState().apply({
      ...BASE_MACHINE,
      roles: {
        stt: { backend: 'ct2', device: 'cpu', measured_s: 0.5, budget_s: 0.7, met: true },
        addressing: { absent: 'disabled by configuration' },
      },
    }, 1); });
    openRuntime();
    expect(screen.getByText(/unavailable on this machine — disabled by configuration/)).toBeInTheDocument();
    // no control rendered for an absent role — there is nothing here that could write to it
    expect(screen.queryByRole('button', { name: /addressing/i })).not.toBeInTheDocument();
  });

  // The Part column names each engine part in plain words. The id (`stt`)
  // is still the key; only the label changes. An id with no label falls
  // back to the raw id, so a backend that adds a part is never hidden.
  test('the Part column shows plain labels for stt and tts, and the raw id for an unknown part', () => {
    act(() => { useMachine.getState().apply({
      ...BASE_MACHINE,
      roles: {
        stt: { backend: 'ct2', device: 'cpu', measured_s: 0.5, budget_s: 0.7, met: true },
        tts: { backend: 'kokoro_torch', device: 'cpu', measured_s: 1.0, budget_s: 1.2, met: true },
        gizmo: { backend: 'future_backend', device: 'cpu' },
      },
    }, 1); });
    openRuntime();
    expect(screen.getByRole('rowheader', { name: 'Speech recognition' })).toBeInTheDocument();
    expect(screen.getByRole('rowheader', { name: 'Voice' })).toBeInTheDocument();
    expect(screen.getByRole('rowheader', { name: 'gizmo' })).toBeInTheDocument();
    expect(screen.queryByRole('rowheader', { name: 'stt' })).not.toBeInTheDocument();
    expect(screen.queryByRole('rowheader', { name: 'tts' })).not.toBeInTheDocument();
  });
});

describe('Runtime — Engine on this machine, services (platform-independence T2.10)', () => {
  const openRuntime = () => {
    render(<MemoryRouter initialEntries={['/settings/engine']}><EngineGroup /></MemoryRouter>);
    fireEvent.click(screen.getByRole('tab', { name: 'Diagnostics' }));
  };

  test('a Mac session shows all eight services, seven as plain names and audio with its measurement', () => {
    act(() => { useMachine.getState().apply({
      ...BASE_MACHINE,
      services: {
        keep_awake: 'caffeinate',
        autostart: 'launchd',
        device_changes: 'coreaudio',
        secrets: 'keyring.macOS.Keyring',
        file_lock: 'flock',
        mic_permission: 'tcc_helper',
        terminal: 'pty',
        audio: {
          implementation: 'coreaudio_vpio',
          candidates_tried: ['coreaudio_vpio'],
          duplex: true,
          half_duplex_while_rendering: false,
          input: 'built-in mic',
          output: 'built-in speaker',
          cancellation: 'active',
          verdict: 'erle +21.0 dB',
          round_trip_ms: 46,
          bypass_supported: true,
        },
      },
    }, 1); });
    openRuntime();
    for (const label of ['Keep awake', 'Start at login', 'Audio device changes', 'Saved credentials', 'One copy at a time', 'Microphone permission', 'Built-in terminal', 'Microphone and speaker']) {
      expect(screen.getByText(label)).toBeInTheDocument();
    }
    expect(screen.getByText('caffeinate')).toBeInTheDocument();
    expect(screen.getByText('coreaudio_vpio')).toBeInTheDocument();
    expect(screen.getByText(/built-in mic → built-in speaker/)).toBeInTheDocument();
    expect(screen.getByText('46ms round trip')).toBeInTheDocument();
    expect(screen.getByText(/active — erle \+21\.0 dB/)).toBeInTheDocument();
  });

  // Simulates a Windows target: `windows/terminal.py` declares itself
  // `Absent("not available on Windows in this release")` (T2.3) rather
  // than raising, and the report renders that as `{"absent": reason}`
  // (T2.10) — the done-condition's second clause, proved without needing
  // Windows hardware in this repo.
  test('a simulated Windows target renders the terminal row unavailable, disabled, with its reason', () => {
    act(() => { useMachine.getState().apply({
      ...BASE_MACHINE,
      services: {
        keep_awake: 'set_thread_execution_state',
        terminal: { absent: 'not available on Windows in this release' },
      },
    }, 1); });
    openRuntime();
    const row = screen.getByText('Built-in terminal').closest('[aria-disabled="true"]');
    expect(row).toBeInTheDocument();
    expect(within(row as HTMLElement).getByText(
      'unavailable on this machine — not available on Windows in this release',
    )).toBeInTheDocument();
    // present rows nearby stay enabled — this is one disabled row, not the whole list
    expect(screen.getByText('set_thread_execution_state').closest('[aria-disabled]')).not.toBeInTheDocument();
  });

  test('nothing verified: the audio row carries the same declared fallback sentence as audio_health, not a shorter reason', () => {
    act(() => { useMachine.getState().apply({
      ...BASE_MACHINE,
      services: {
        audio: {
          absent: 'speaker mode unavailable — echo cancellation could not be '
            + 'verified on this machine; use earphones, or open Settings › '
            + 'Audio for what was tried',
          candidates_tried: ['coreaudio_vpio'],
        },
      },
    }, 1); });
    openRuntime();
    expect(screen.getByText(/unavailable on this machine — speaker mode unavailable — echo cancellation/))
      .toBeInTheDocument();
  });
});

describe('Runtime — Audio (platform-independence T2.9)', () => {
  const openRuntime = () => {
    render(<MemoryRouter initialEntries={['/settings/engine']}><EngineGroup /></MemoryRouter>);
    fireEvent.click(screen.getByRole('tab', { name: 'Diagnostics' }));
  };

  test('an older backend with no audio_health key at all reads as not reported, not a crash', () => {
    const { audio_health: _audioHealth, ...withoutAudioHealth } = BASE_MACHINE;
    act(() => { useMachine.getState().apply(withoutAudioHealth as typeof BASE_MACHINE, 1); });
    openRuntime();
    // Scoped to the Audio section on purpose. "Engine on this machine" renders
    // the identical sentence from the same `Notice` when it has no roles, so an
    // unscoped `getByText` matches two nodes and throws — which reads as a
    // product failure and is not one. Asking inside the section also makes this
    // stricter than it looks: a crash here would be swallowed by
    // `EngineSection`'s ErrorBoundary and the notice would be gone, so finding
    // it in place IS the "not a crash" half of the assertion.
    const audio = screen.getByRole('heading', { name: 'Audio' }).closest('section')!;
    expect(within(audio).getByText('Not reported by this backend.')).toBeInTheDocument();
  });

  test('watchdog is a different fact and never shows in the Audio row', () => {
    act(() => { useMachine.getState().apply({
      ...BASE_MACHINE,
      audio_health: { watchdog: 'ok', coreaudio_vpio: 'active' },
    }, 1); });
    openRuntime();
    expect(screen.getByText('coreaudio_vpio')).toBeInTheDocument();
    expect(screen.queryByText('watchdog')).not.toBeInTheDocument();
  });

  test('a remote sink adopted reads inactive, never absent', () => {
    act(() => { useMachine.getState().apply({
      ...BASE_MACHINE,
      audio_health: { watchdog: 'ok', coreaudio_vpio: 'inactive (remote sink adopted)' },
    }, 1); });
    openRuntime();
    expect(screen.getByText('inactive (remote sink adopted)')).toBeInTheDocument();
  });

  test('nothing verified: the declared fallback sentence shows in full, not a log line', () => {
    act(() => { useMachine.getState().apply({
      ...BASE_MACHINE,
      audio_health: {
        watchdog: 'ok',
        audio: 'speaker mode unavailable — echo cancellation could not be '
          + 'verified on this machine; use earphones, or open Settings › '
          + 'Audio for what was tried',
      },
    }, 1); });
    openRuntime();
    expect(screen.getByText(/speaker mode unavailable — echo cancellation could not be verified/))
      .toBeInTheDocument();
  });
});

describe('Runtime — model tier (platform-independence T3.7)', () => {
  const openRuntime = () => {
    render(<MemoryRouter initialEntries={['/settings/engine']}><EngineGroup /></MemoryRouter>);
    fireEvent.click(screen.getByRole('tab', { name: 'Diagnostics' }));
  };

  test('an older backend / a machine that has never measured shows no row at all', () => {
    act(() => { useMachine.getState().apply(BASE_MACHINE, 1); });
    openRuntime();
    expect(screen.queryByText('Speech recognition model tier')).not.toBeInTheDocument();
  });

  test('a small verdict names the missed ceiling; re-measure is wired and calls the act', () => {
    useWiredStore.setState({ acts: new Set(['remeasure_model_tier']) });
    act(() => { useMachine.getState().apply({
      ...BASE_MACHINE,
      model_tier: { tier: 'small', reason: 'measured', target: 'linux-x64', accelerated: false,
                    measured_s: 2.5, measured_at: 1700000000, trigger: 'first_boot' },
    }, 1); });
    openRuntime();
    expect(screen.getByText('Speech recognition model tier')).toBeInTheDocument();
    expect(screen.getByText('small')).toBeInTheDocument();
    expect(screen.getByText(/2\.50s pass.*over the 2\.0s ceiling/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /re-measure/ }));
    expect(mockAct).toHaveBeenCalledWith('remeasure_model_tier', {}, expect.any(Function));
  });

  test('a ladder step-down names the tier the pass ran on; small under the ceiling is not a miss', () => {
    act(() => { useMachine.getState().apply({
      ...BASE_MACHINE,
      model_tier: { tier: 'base', reason: 'measured', target: 'windows-arm64', accelerated: false,
                    measured_s: 4.0, measured_at: 1700000000, trigger: 'backend_changed',
                    backend: 'whisper_onnx', measured_tier: 'small' },
    }, 1); });
    openRuntime();
    expect(screen.getByText('base')).toBeInTheDocument();
    expect(screen.getByText('4.00s pass on small — over the 2.0s ceiling')).toBeInTheDocument();

    act(() => { useMachine.getState().apply({
      ...BASE_MACHINE,
      model_tier: { tier: 'small', reason: 'measured', target: 'windows-arm64', accelerated: false,
                    measured_s: 1.2, measured_at: 1700000000, trigger: 'first_boot',
                    backend: 'whisper_onnx', measured_tier: 'small' },
    }, 2); });
    expect(screen.getByText('1.20s pass')).toBeInTheDocument();
    expect(screen.queryByText(/over the 2\.0s ceiling/)).not.toBeInTheDocument();
  });

  test('while a graphics card serves speech the tier row says it is not used (W05/W16)', () => {
    act(() => { useMachine.getState().apply({
      ...BASE_MACHINE,
      roles: { stt: { backend: 'whisper_dml', device: 'gpu', adapter: 'NVIDIA T4' } },
      model_tier: { tier: 'small', reason: 'measured', target: 'windows-x64', accelerated: true,
                    measured_s: 2.5, measured_at: 1700000000, trigger: 'first_boot' },
    }, 1); });
    openRuntime();
    expect(screen.getByText('not used while the graphics card serves')).toBeInTheDocument();
    expect(screen.queryByText(/over the 2\.0s ceiling/)).not.toBeInTheDocument();
  });

  test('the Mac-exempt reason reads as such, not as a measurement verdict', () => {
    act(() => { useMachine.getState().apply({
      ...BASE_MACHINE,
      model_tier: { tier: 'turbo', reason: 'mac-exempt', target: 'darwin-arm64', accelerated: true,
                    measured_s: 0.37, measured_at: 1700000000, trigger: 'first_boot' },
    }, 1); });
    openRuntime();
    expect(screen.getByText('turbo')).toBeInTheDocument();
    expect(screen.getByText('this machine never drops tier')).toBeInTheDocument();
  });

  test('a refusal from an unwired act (no_ears, text mode) shows the reason inline', async () => {
    useWiredStore.setState({ acts: new Set(['remeasure_model_tier']) });
    mockAct.mockImplementation((_name: string, _params: unknown,
                                cb?: (ok: boolean, why: string, data: unknown) => void) =>
      cb?.(false, "the engine wasn't loaded this session (text mode) — nothing to re-measure", {}));
    act(() => { useMachine.getState().apply({
      ...BASE_MACHINE,
      model_tier: { tier: 'turbo', reason: 'no-measurement', target: 'linux-x64', accelerated: false,
                    measured_s: null, measured_at: 0, trigger: 'first_boot' },
    }, 1); });
    openRuntime();
    fireEvent.click(screen.getByRole('button', { name: /re-measure/ }));
    expect(await screen.findByText(/nothing to re-measure/)).toBeInTheDocument();
  });

  test('not wired renders a disabled placeholder, not a live button', () => {
    useWiredStore.setState({ acts: new Set() });
    act(() => { useMachine.getState().apply({
      ...BASE_MACHINE,
      model_tier: { tier: 'small', reason: 'measured', target: 'linux-x64', accelerated: false,
                    measured_s: 2.5, measured_at: 1700000000, trigger: 'first_boot' },
    }, 1); });
    openRuntime();
    const button = screen.getByRole('button', { name: /re-measure/ });
    expect(button).toBeDisabled();
    fireEvent.click(button);
    expect(mockAct).not.toHaveBeenCalled();
  });
});
