/** Per-agent model override: hidden until asked for, one engine + model
 *  line, and "Always use this engine" never takes effect without an
 *  explicit confirmation. Mocked connection — no live session. */
import { fireEvent, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { renderWithProviders as render, chooseOption, openDropdown } from '../../testUtils';
import { useExtensions, useSettings } from '../../store/slices';
import { useWiredStore } from '../../store/wired';
import { EngineTable } from '../settings/Engine';
import { AgentsListScreen } from './AgentsListScreen';

const mockAct = vi.fn();
vi.mock('../../connection/connection', () => ({
  connection: {
    act: (...args: unknown[]) => mockAct(...args),
    query: () => Promise.reject(new Error('not connected')),
  },
}));

const model = (id: string, tier: string) => ({ id, label: '', tier, description: '', default: false });
const CATALOGS = {
  claude: { platform: 'claude', source: 'registry' as const, authoritative: false, at: null, error: null,
    models: [model('haiku', 'light'), model('sonnet', 'standard'), model('opus', 'deep')] },
  codex: { platform: 'codex', source: 'cli' as const, authoritative: true, at: 1, error: null,
    models: [model('gpt-6.1-sol', 'standard'), model('gpt-6.1-astra', 'deep')] },
};

const agent = (slug: string, name: string, tier: string, system = false) => ({
  kind: 'agent', slug, name, use_when: `${name} work`, enabled: true, system, products: [],
  source: null, auto_update: 'inherit', modified: null, update_available: false,
  updated_at: 0, last_used_at: null, tier, mandate: 'code', spoken: '',
});

type Overrides = Record<string, { platform: string; model: string; always: boolean; missing: boolean; unavailable: string }>;

function seed(overrides: Overrides = {}) {
  useSettings.getState().apply({
    ...BASE_SETTINGS,
    engine: {
      platform: 'claude', platforms: ['claude', 'codex'],
      rows: {
        light: { alias: null, pinned: false, source: 'default' as const },
        standard: { alias: null, pinned: false, source: 'default' as const },
        deep: { alias: null, pinned: false, source: 'default' as const },
      },
      cli_version: '', mapped_at: null, mapping: { state: 'never' as const, note: null, at: null },
      availability: [
        { id: 'claude', label: 'Claude Code', installed: true, auth: 'authenticated' },
        { id: 'codex', label: 'Codex', installed: true, auth: 'authenticated' },
      ],
      catalogs: CATALOGS,
      agent_overrides: overrides,
    },
  } as never, 1);
  useExtensions.getState().apply({
    ...BASE_EXTENSIONS,
    agents: [agent('designer', 'Designer', 'deep'), agent('builder', 'Builder', 'standard'),
      agent('hard', 'Specialist', 'deep', true)],
  } as never, 1);
}

const BASE_SETTINGS = useSettings.getState().data;
const BASE_EXTENSIONS = useExtensions.getState().data;

beforeEach(() => {
  useWiredStore.getState().setFromHello({ settings: 1 }, ['set_agent_model', 'set_engine_row'], [], undefined, []);
  mockAct.mockReset();
  mockAct.mockImplementation((_n: string, _p: unknown, cb?: (ok: boolean, why: string) => void) => cb?.(true, ''));
});

afterEach(() => {
  useSettings.getState().apply(BASE_SETTINGS, -1);
  useExtensions.getState().apply(BASE_EXTENSIONS, -1);
});

const list = (path = '/extensions/agents') => render(<MemoryRouter initialEntries={[path]}><AgentsListScreen /></MemoryRouter>);

describe('Agents list — model override', () => {
  test('an agent with no override looks as before: tier chip, no badge, no dropdowns', () => {
    seed();
    list();
    expect(screen.getAllByText('deep · code').length).toBe(2);
    expect(screen.queryByText('gpt-6.1-astra')).not.toBeInTheDocument();
    expect(screen.queryByRole('combobox')).not.toBeInTheDocument();
    expect(screen.getAllByRole('button', { name: /Model override for/ }).length).toBe(3);
  });

  test('an overridden agent carries a badge naming the model, and keeps its tier chip', () => {
    seed({ designer: { platform: 'codex', model: 'gpt-6.1-astra', always: false, missing: false, unavailable: '' } });
    list();
    expect(screen.getByText('gpt-6.1-astra')).toBeInTheDocument();
    expect(screen.getAllByText('deep · code').length).toBe(2);
  });

  test('the button reveals ONE engine + model line; models are that engine\'s', () => {
    seed();
    list();
    fireEvent.click(screen.getByRole('button', { name: 'Model override for Designer' }));
    const engine = screen.getByRole('combobox', { name: 'Designer override engine' });
    expect(engine).toHaveAttribute('data-value', 'claude');
    chooseOption(engine, 'codex');
    const models = screen.getByRole('combobox', { name: 'Designer override model' });
    expect(openDropdown(models).getByRole('option', { name: 'use tier default (deep)' })).toBeInTheDocument();
    expect(openDropdown(models).getByRole('option', { name: 'gpt-6.1-astra' })).toBeInTheDocument();
    expect(mockAct).not.toHaveBeenCalled();
    chooseOption(models, 'gpt-6.1-astra');
    expect(mockAct).toHaveBeenCalledWith('set_agent_model',
      { slug: 'designer', platform: 'codex', model: 'gpt-6.1-astra', always: false }, expect.any(Function));
  });

  test('Always use this engine: nothing is sent until the confirmation is accepted', () => {
    seed({ designer: { platform: 'codex', model: 'gpt-6.1-astra', always: false, missing: false, unavailable: '' } });
    list();
    fireEvent.click(screen.getByRole('button', { name: 'Model override for Designer' }));
    const box = screen.getByRole('checkbox', { name: /Always use this engine/ });
    expect(box).not.toBeChecked();
    fireEvent.click(box);
    expect(mockAct).not.toHaveBeenCalled();
    const dialog = screen.getByRole('alertdialog');
    expect(dialog).toHaveTextContent('Designer will always run on Codex (gpt-6.1-astra), whatever engine Ginu is using');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }));
    expect(mockAct).not.toHaveBeenCalled();
    fireEvent.click(box);
    fireEvent.click(within(screen.getByRole('alertdialog')).getByRole('button', { name: 'Continue' }));
    expect(mockAct).toHaveBeenCalledWith('set_agent_model',
      { slug: 'designer', platform: 'codex', model: 'gpt-6.1-astra', always: true }, expect.any(Function));
  });

  test('unticking needs no confirmation', () => {
    seed({ designer: { platform: 'codex', model: 'gpt-6.1-astra', always: true, missing: false, unavailable: '' } });
    list();
    fireEvent.click(screen.getByRole('button', { name: 'Model override for Designer' }));
    fireEvent.click(screen.getByRole('checkbox', { name: /Always use this engine/ }));
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();
    expect(mockAct).toHaveBeenCalledWith('set_agent_model',
      { slug: 'designer', platform: 'codex', model: 'gpt-6.1-astra', always: false }, expect.any(Function));
  });

  test('the checkbox waits for a model', () => {
    seed();
    list();
    fireEvent.click(screen.getByRole('button', { name: 'Model override for Builder' }));
    expect(screen.getByRole('checkbox', { name: /Always use this engine/ })).toBeDisabled();
  });

  test('a model gone from the list says the agent runs its tier', () => {
    seed({ designer: { platform: 'codex', model: 'gpt-6.1-astra', always: false, missing: true, unavailable: '' } });
    list();
    fireEvent.click(screen.getByRole('button', { name: 'Model override for Designer' }));
    expect(screen.getByText(/Codex no longer offers gpt-6.1-astra\. Designer runs its deep tier/)).toBeInTheDocument();
  });

  test('?tier=deep&override=open filters to that tier with every override line open', () => {
    seed();
    list('/extensions/agents?tier=deep&override=open');
    expect(screen.queryByText('Builder')).not.toBeInTheDocument();
    expect(screen.getByRole('combobox', { name: 'Designer override engine' })).toBeInTheDocument();
    expect(screen.getByRole('combobox', { name: 'Specialist override engine' })).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'show all' })).toBeInTheDocument();
  });
});

describe('Settings › Engine — the per-tier line', () => {
  test('always shown: an invitation with none, a count with some', () => {
    seed({ designer: { platform: 'codex', model: 'gpt-6.1-astra', always: false, missing: false, unavailable: '' } });
    render(<MemoryRouter><EngineTable /></MemoryRouter>);
    expect(screen.getByRole('button', { name: /1 agent overrides this/ })).toBeInTheDocument();
    expect(screen.getAllByRole('button', { name: /Set a model per agent/ }).length).toBe(2);
  });
});
