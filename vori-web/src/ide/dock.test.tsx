/**
 * T17 — the VS Code dock on the orbit, the rack row, the board group and the
 * header chip. The layout is pure, so its guarantees are asserted on numbers:
 * the folder node at the dock, satellites around it and never on a ring, and
 * a lane's slot untouched by anything the dock does.
 */
import { fireEvent, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, test, vi } from 'vitest';
import type { AgentRecord, IdeTab } from 'vori-types';
import { renderWithProviders as render } from '../testUtils';
import { Orbital, Rack, layout } from '../components/Orbital';
import { IdeChip } from '../components/IdeChip';
import { useIde } from '../store/slices';
import { DOCK_R, MAX_SATELLITES, SATELLITE_R, dockLayout, folderUri, tabUri } from './dock';
import { IdeBoardGroup, isIdeTab } from './IdeBoardGroup';

const mockAct = vi.fn();
vi.mock('../connection/connection', () => ({
  connection: { act: (...a: unknown[]) => mockAct(...a), query: vi.fn() },
}));

// the three lane rings' radii as Orbital.tsx draws them
const RINGS = [84, 104, 124];

function tab(n: number, over: Partial<IdeTab> = {}): IdeTab {
  return {
    id: `vscode-app-${n}`, label: `vscode-app-${n}`, folder: '/work/app', title: `chat ${n}`,
    status: 'idle', connected: true, touching: [], model: 'auto', opened_at: n, lines: [], ...over,
  };
}
function lane(label: string, over: Partial<AgentRecord> = {}): AgentRecord {
  return { label, status: 'running', role: 'specialist', ...over } as AgentRecord;
}
const dist = (p: { x: number; y: number }) => Math.hypot(p.x - 150, p.y - 150);
const at = (angle: number, r: number, c = { x: 150, y: 150 }) => ({
  x: c.x + r * Math.cos((angle * Math.PI) / 180), y: c.y + r * Math.sin((angle * Math.PI) / 180),
});

describe('dockLayout', () => {
  test('the folder node sits at the dock, past every lane ring, and satellites ring the node', () => {
    const [node, ...rest] = dockLayout([tab(1), tab(2), tab(3)]);
    expect(rest).toEqual([]);
    expect(node.angle).toBe(90);
    const centre = at(node.angle, DOCK_R);
    expect(DOCK_R).toBeGreaterThan(Math.max(...RINGS) + SATELLITE_R);
    for (const s of node.satellites) {
      const p = at(s.angle, SATELLITE_R, centre);
      expect(Math.hypot(p.x - centre.x, p.y - centre.y)).toBeCloseTo(SATELLITE_R);
      // never on a lane ring: clear of every one of them by a real margin
      for (const ring of RINGS) expect(Math.abs(dist(p) - ring)).toBeGreaterThan(8);
    }
  });

  test('three tabs are three satellites, in strip order; nine fold into seven and +2', () => {
    const three = dockLayout([tab(3), tab(1), tab(2)])[0];
    expect(three.satellites.map((s) => s.tab?.id)).toEqual(['vscode-app-1', 'vscode-app-2', 'vscode-app-3']);
    const nine = dockLayout(Array.from({ length: 9 }, (_, i) => tab(i + 1)))[0];
    expect(nine.satellites).toHaveLength(MAX_SATELLITES);
    expect(nine.satellites.filter((s) => s.tab).length).toBe(MAX_SATELLITES - 1);
    expect(nine.satellites.at(-1)).toMatchObject({ tab: null, more: 2 });
  });

  test('only a connected folder gets a node; several spread within ±20° of the bottom; a parked tab keeps its satellite', () => {
    const tabs = [
      tab(1, { folder: '/a' }), tab(2, { folder: '/b', status: 'parked' }),
      tab(3, { folder: '/c' }), tab(4, { folder: '/gone', connected: false }),
    ];
    const nodes = dockLayout(tabs);
    expect(nodes.map((n) => n.folder)).toEqual(['/a', '/b', '/c']);
    expect(nodes.map((n) => n.angle)).toEqual([70, 90, 110]);
    expect(nodes[1].satellites).toHaveLength(1);
    expect(dockLayout([tab(1, { connected: false })])).toEqual([]);
  });

  test('lane positions do not change when a node or a satellite appears', () => {
    const lanes = [lane('a'), lane('b'), lane('c', { status: 'blocked' })];
    const before = layout(lanes).map((n) => [n.r.label, n.ring, n.angle]);
    // a VS Code tab arrives in the agents slice as a running record…
    const withTabs = [...lanes, lane('vscode-app-1', { kind: 'ide', status: 'running', workdir: '/work/app' }),
      lane('vscode-app-2', { kind: 'ide', status: 'blocked', workdir: '/work/app' })];
    expect(layout(withTabs).map((n) => [n.r.label, n.ring, n.angle])).toEqual(before);
    // …and the dock is a function of the tabs alone: it cannot see a lane
    const one = dockLayout([tab(1)])[0];
    const four = dockLayout([tab(1), tab(2), tab(3), tab(4)])[0];
    expect(one.angle).toBe(four.angle);
    expect(layout(lanes).map((n) => [n.r.label, n.ring, n.angle])).toEqual(before);
  });
});

describe('uris', () => {
  test('the folder link and the tab link', () => {
    expect(folderUri('vscode', '/Users/me/my proj')).toBe('vscode://file/Users/me/my%20proj');
    expect(folderUri('cursor', 'C:\\Users\\me')).toBe('cursor://file/C:/Users/me');
    expect(tabUri('vscode-insiders', 'vscode-app-2')).toBe('vscode-insiders://ginu.ginu/open?tab=vscode-app-2');
  });
});

function setTabs(tabs: IdeTab[]) {
  useIde.getState().apply({ tabs: Object.fromEntries(tabs.map((t) => [t.id, t])), models: [] }, 1);
}
const wrap = (ui: React.ReactElement) => render(<MemoryRouter>{ui}</MemoryRouter>);

describe('the orbit', () => {
  beforeEach(() => { mockAct.mockClear(); });

  test('three tabs draw three satellites around one dock node; a running tab takes no lane', () => {
    const tabs = [tab(1), tab(2, { status: 'running' }), tab(3, { status: 'blocked' })];
    const records = tabs.map((t) => lane(t.id, { kind: 'ide', status: t.status, workdir: t.folder }));
    const { container } = wrap(<Orbital records={records} ide={Object.fromEntries(tabs.map((t) => [t.id, t]))} />);
    expect(container.querySelectorAll('[data-dock-node]')).toHaveLength(1);
    const sats = [...container.querySelectorAll('[data-satellite]')];
    expect(sats.map((s) => s.getAttribute('data-state'))).toEqual(['idle', 'busy', 'waiting']);
    // no lane node was drawn for the running tab
    expect(container.querySelectorAll('[aria-label="the living mark"] > g[style*="cursor"]')).toHaveLength(0);
  });

  test('an unconnected folder and a phone-less engine draw no dock', () => {
    const t = tab(1, { connected: false });
    const { container } = wrap(<Orbital records={[]} ide={{ [t.id]: t }} />);
    expect(container.querySelectorAll('[data-dock-node]')).toHaveLength(0);
    const none = wrap(<Orbital records={[]} />);
    expect(none.container.querySelectorAll('[data-dock-node]')).toHaveLength(0);
  });

  test('the rack puts the folder first, with its tab lines and Show stream', () => {
    const t = tab(1, { status: 'running', touching: ['/work/app/src/parse.ts'], title: 'parser fix' });
    wrap(<Rack records={[lane('x')]} ide={{ [t.id]: t }} />);
    const row = document.querySelector('[data-rack-folder]')!;
    expect(row.nextElementSibling?.tagName).toBe('BUTTON');   // the lane row follows it
    expect(row.textContent).toContain('“parser fix” · editing parse.ts');
    fireEvent.click(screen.getByText('Show stream'));
    expect(mockAct).toHaveBeenCalledWith('show_agent', { label: 'vscode-app-1' });
  });
});

describe('the board group and the header chip', () => {
  beforeEach(() => { mockAct.mockClear(); });

  test('one card per open tab under its folder, Close chat the only action', () => {
    const rec = (n: number, over: Partial<AgentRecord> = {}) =>
      lane(`vscode-app-${n}`, { kind: 'ide', status: 'idle', workdir: '/work/app', title: `chat ${n}`, ...over });
    render(<IdeBoardGroup records={[rec(1), rec(2, { status: 'parked' }), rec(3, { status: 'done' }), lane('lane-1')]} />);
    expect(document.querySelectorAll('[data-ide-card]')).toHaveLength(2);
    expect(screen.getAllByRole('button').map((b) => b.textContent)).toEqual(['Close chat', 'Close chat']);
    fireEvent.click(screen.getAllByText('Close chat')[0]);
    expect(mockAct).toHaveBeenCalledWith('ide_close', { tab_id: 'vscode-app-1' }, expect.any(Function));
  });

  test('a lane alone draws no group', () => {
    const { container } = render(<IdeBoardGroup records={[lane('lane-1')]} />);
    expect(container.firstChild).toBeNull();
  });

  test('the chip counts the open tabs of connected folders, and is absent with none', () => {
    setTabs([]);
    const { container, rerender } = render(<IdeChip />);
    expect(container.firstChild).toBeNull();
    setTabs([tab(1), tab(2), tab(3, { folder: '/gone', connected: false })]);
    rerender(<IdeChip />);
    expect(container.textContent).toContain('VS Code connected · 2 chats');
  });
});

describe('the System overview after the window closes', () => {
  // The overview's orbit draws the dock from the `ide` slice and its header
  // counts the agents slice. The engine closes a window's chats together
  // (`ide_closed` patch pops the tab; the record goes `done`): all three
  // places must drop it, not leave an idle chat behind.
  test('the dock node and the board group are gone once the chat is closed', () => {
    const open = tab(1);
    expect(dockLayout([open]).map((d) => d.folder)).toEqual(['/work/app']);
    const closed = { ...open, status: 'done' } as unknown as IdeTab;
    // a closed tab is not on the slice at all, and if a stale copy lingers it
    // is not an open chat on the board either
    expect(dockLayout([])).toEqual([]);
    expect(isIdeTab({ label: 'vscode-app-1', kind: 'ide', status: closed.status } as AgentRecord)).toBe(false);
    expect(isIdeTab({ label: 'vscode-app-1', kind: 'ide', status: 'idle' } as AgentRecord)).toBe(true);
  });

  test('the rendered orbit drops the folder when the slice loses the tab', () => {
    const t = tab(1);
    const { container, rerender } = wrap(<Orbital records={[]} ide={{ [t.id]: t }} />);
    expect(container.querySelector('[data-dock-node="/work/app"]')).not.toBeNull();
    // the engine closed the chat: the slice no longer carries it
    rerender(<MemoryRouter><Orbital records={[]} ide={{}} /></MemoryRouter>);
    expect(container.querySelector('[data-dock-node="/work/app"]')).toBeNull();
  });
});
