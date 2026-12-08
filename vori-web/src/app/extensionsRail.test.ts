import { describe, expect, test } from 'vitest';
import type { ExtensionsSlice } from 'vori-types';
import { extensionsRailTo, hasAnyExtensions } from './extensionsRail';

function emptySlice(): ExtensionsSlice {
  return {
    agents: [], skills: [], triggers: [], integrations: [], workflows: [],
    surfaces: [], vocabulary: {}, packs: [], counts: {}, policy: {},
  };
}

describe('extensionsRailTo', () => {
  test('nothing anywhere yet: the overview, not the last tab', () => {
    expect(hasAnyExtensions(emptySlice())).toBe(false);
    expect(extensionsRailTo(emptySlice(), 'triggers')).toBe('/extensions');
  });

  test('something exists somewhere: the last-used tab', () => {
    const data = { ...emptySlice(), skills: [{} as never] };
    expect(hasAnyExtensions(data)).toBe(true);
    expect(extensionsRailTo(data, 'triggers')).toBe('/extensions/triggers');
  });

  test('an item in an area other than the last-used tab still counts', () => {
    const data = { ...emptySlice(), workflows: [{} as never] };
    expect(extensionsRailTo(data, 'agents')).toBe('/extensions/agents');
  });
});
