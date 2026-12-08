/**
 * The view declaration (remote-state-transport design §5.1, build L4):
 * `surfaceFor`/`entityFor` are the pure route→vocabulary mapping,
 * `useDeclareView` is what actually calls `connection.setView` on every
 * route change and visibility change. `App.tsx`'s own route table is the
 * source of truth for the surface vocabulary — these tests pin the same
 * mapping down independently of it.
 */
import { act, render } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useNavigate } from 'react-router-dom';
import { afterEach, describe, expect, test, vi } from 'vitest';
import { entityFor, itemFor, surfaceFor, useDeclareView } from './nav';
import { connection } from '../connection/connection';

vi.mock('../connection/connection', () => ({
  connection: { setView: vi.fn() },
}));

describe('surfaceFor', () => {
  test('the fixed vocabulary of App.tsx\'s route table', () => {
    expect(surfaceFor('/')).toBe('home');
    expect(surfaceFor('/agents')).toBe('agents');
    expect(surfaceFor('/agents/pi-t17')).toBe('agents');
    expect(surfaceFor('/tasks')).toBe('tasks');
    expect(surfaceFor('/work/projects')).toBe('work');
    expect(surfaceFor('/memory')).toBe('memory');
    expect(surfaceFor('/extensions/triggers/x/runs')).toBe('extensions');
    expect(surfaceFor('/shell/abc')).toBe('shell');
    expect(surfaceFor('/settings/appearance')).toBe('settings');
    expect(surfaceFor('/live')).toBe('live');
    expect(surfaceFor('/library')).toBe('library');
    expect(surfaceFor('/more')).toBe('more');
    expect(surfaceFor('/attention')).toBe('attention');
    expect(surfaceFor('/gate')).toBe('gate');
  });
});

describe('itemFor — which rail item a path lights', () => {
  const labelOf = (p: string) => itemFor(p)?.label;

  test('a section lights on its own page and on every sub-route', () => {
    expect(labelOf('/shell')).toBe('Shell');
    expect(labelOf('/shell/abc')).toBe('Shell');
    expect(labelOf('/memory')).toBe('Memory');
    expect(labelOf('/memory/x')).toBe('Memory');
    expect(labelOf('/agents')).toBe('Agents');
    expect(labelOf('/agents/x')).toBe('Agents');
    expect(labelOf('/tasks')).toBe('Tasks');
    expect(labelOf('/tasks/x')).toBe('Tasks');
    expect(labelOf('/work/projects')).toBe('Work');
    expect(labelOf('/work/projects/y')).toBe('Work');
    expect(labelOf('/extensions')).toBe('Extensions');
    expect(labelOf('/extensions/agents')).toBe('Extensions');
    expect(labelOf('/settings')).toBe('Settings');
    expect(labelOf('/settings/appearance')).toBe('Settings');
  });

  test('Home is an exact match and lights nothing else', () => {
    expect(labelOf('/')).toBe('Home');
    expect(labelOf('/shell/abc')).not.toBe('Home');
    expect(labelOf('/nope')).toBeUndefined();
  });

  test('refusal: a prefix that is only a string prefix does not match', () => {
    expect(labelOf('/shellfoo')).toBeUndefined();
    expect(labelOf('/settingsx')).toBeUndefined();
    expect(labelOf('/memoryx')).toBeUndefined();
    expect(labelOf('/agentsx/1')).toBeUndefined();
    expect(labelOf('/tasksboard')).toBeUndefined();
    expect(labelOf('/workspace')).toBeUndefined();
    expect(labelOf('/extensionsx')).toBeUndefined();
  });
});

describe('entityFor', () => {
  test('the level-2 key of a surface with one, undefined otherwise', () => {
    expect(entityFor('/agents/pi-t17', 'agents')).toBe('pi-t17');
    expect(entityFor('/work/projects/proj-x', 'work')).toBe('proj-x');
    expect(entityFor('/shell/sh-1', 'shell')).toBe('sh-1');
    expect(entityFor('/agents', 'agents')).toBeUndefined();
    expect(entityFor('/tasks', 'tasks')).toBeUndefined();
    expect(entityFor('/settings/appearance', 'settings')).toBeUndefined();
  });

  test('on Home, the task its detail popup has open — so the Mac sends that record first', () => {
    expect(entityFor('/', 'home', '?task=pi-t17')).toBe('pi-t17');
    expect(entityFor('/', 'home', '?view=feed')).toBeUndefined();
    expect(entityFor('/', 'home')).toBeUndefined();
  });
});

function Harness() {
  useDeclareView();
  return null;
}

afterEach(() => {
  vi.mocked(connection.setView).mockReset();
});

describe('useDeclareView', () => {
  test('declares the route\'s surface and entity on mount', () => {
    render(
      <MemoryRouter initialEntries={['/agents/pi-t17']}>
        <Harness />
      </MemoryRouter>,
    );
    expect(connection.setView).toHaveBeenCalledWith('agents', 'pi-t17', true);
  });

  test('re-declares on a route change', () => {
    let navigate: ReturnType<typeof useNavigate>;
    function Nav() {
      navigate = useNavigate();
      return <Harness />;
    }
    render(
      <MemoryRouter initialEntries={['/agents']}>
        <Routes>
          <Route path="*" element={<Nav />} />
        </Routes>
      </MemoryRouter>,
    );
    expect(connection.setView).toHaveBeenLastCalledWith('agents', undefined, true);
    act(() => { navigate('/work/projects/proj-x'); });
    expect(connection.setView).toHaveBeenLastCalledWith('work', 'proj-x', true);
  });

  test('re-declares Home with the tapped task, and without it once closed', () => {
    let navigate: ReturnType<typeof useNavigate>;
    function Nav() {
      navigate = useNavigate();
      return <Harness />;
    }
    render(
      <MemoryRouter initialEntries={['/']}>
        <Routes>
          <Route path="*" element={<Nav />} />
        </Routes>
      </MemoryRouter>,
    );
    expect(connection.setView).toHaveBeenLastCalledWith('home', undefined, true);
    act(() => { navigate('/?task=old-task'); });
    expect(connection.setView).toHaveBeenLastCalledWith('home', 'old-task', true);
    act(() => { navigate('/'); });
    expect(connection.setView).toHaveBeenLastCalledWith('home', undefined, true);
  });

  test('re-declares on visibility change, with the current visibility', () => {
    render(
      <MemoryRouter initialEntries={['/memory']}>
        <Harness />
      </MemoryRouter>,
    );
    expect(connection.setView).toHaveBeenLastCalledWith('memory', undefined, true);
    Object.defineProperty(document, 'visibilityState', { value: 'hidden', configurable: true });
    act(() => { document.dispatchEvent(new Event('visibilitychange')); });
    expect(connection.setView).toHaveBeenLastCalledWith('memory', undefined, false);
  });
});
