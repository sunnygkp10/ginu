/**
 * All nine settings groups use the available width, whether their
 * capabilities are wired or unavailable. The shared wrapper keeps that
 * behavior consistent when moving between Settings pages.
 */
import { screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, test, vi } from 'vitest';
import { renderWithProviders as render } from '../../testUtils';
import { useSettings } from '../../store/slices';
import { useWiredStore } from '../../store/wired';
import { AppearanceGroup } from './Appearance';
import { ConnectionsGroup } from './Connections';
import { DataGroup } from './Data';
import { EngineGroup } from './Engine';
import { PermissionsGroup } from './Permissions';
import { ProfileGroup } from './Profile';
import { GROUP_MEASURE } from './shared';
import { ShortcutsGroup } from './Shortcuts';
import { UpdatesGroup } from './Updates';
import { VoiceGroup } from './Voice';

vi.mock('../../connection/connection', () => ({
  connection: { act: vi.fn(), query: vi.fn() },
}));

const GROUPS = {
  appearance: AppearanceGroup,
  voice: VoiceGroup,
  shortcuts: ShortcutsGroup,
  permissions: PermissionsGroup,
  profile: ProfileGroup,
  connections: ConnectionsGroup,
  engine: EngineGroup,
  updates: UpdatesGroup,
  data: DataGroup,
};

const BASE_SETTINGS = useSettings.getState().data;

afterEach(() => {
  useSettings.getState().apply(BASE_SETTINGS, -1);
});

/** the class the group's column renders at — the crumb is its first child */
function measureOf(root: Element): string[] {
  return root.className.split(/\s+/).filter((c) => /^(max-)?w-/.test(c));
}

describe('Settings groups — one measure', () => {
  test.each(Object.entries(GROUPS))('%s renders at the shared measure', (key, Group) => {
    const { container } = render(
      <MemoryRouter initialEntries={[`/settings/${key}`]}><Group /></MemoryRouter>,
    );
    const root = container.firstElementChild as Element;
    expect(root).not.toBeNull();
    expect(measureOf(root)).toEqual([GROUP_MEASURE]);
  });

  test('a wired group is no wider than an unwired one', () => {
    useWiredStore.getState().setFromHello(
      { settings: 1, permissions: 1, profile: 1 }, ['set_engine_row', 'set_voice'], [], undefined, [],
    );
    for (const [key, Group] of Object.entries(GROUPS)) {
      const { container, unmount } = render(
        <MemoryRouter initialEntries={[`/settings/${key}`]}><Group /></MemoryRouter>,
      );
      expect(measureOf(container.firstElementChild as Element), key).toEqual([GROUP_MEASURE]);
      // Engine and Voice keep their tabs inside the same Settings measure.
      if (key === 'engine' || key === 'voice') expect(screen.getByRole('tablist')).toBeInTheDocument();
      else expect(screen.queryByRole('tablist')).not.toBeInTheDocument();
      unmount();
    }
  });
});
