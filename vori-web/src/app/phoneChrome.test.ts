import { describe, expect, it } from 'vitest';
import { isTabRoot, phoneChromeFor, TAB_ROOTS, titleCase } from './phoneChrome';

// One row per line of tasks.md §2.2: [path, title, parentTo, tab, infoSurface]
const ROWS: Array<[string, string, string | null, string | null, string | null]> = [
  ['/', '', null, 'home', 'home'],
  ['/live', 'Live', '/', 'live', 'live'],
  ['/agents', 'Agents', '/live', 'live', 'agents'],
  ['/agents/scout', 'scout', '/agents', 'live', 'agents'],
  ['/tasks', 'Tasks', '/live', 'live', 'tasks'],
  ['/shell', 'Shell', '/live', 'live', 'shell'],
  ['/shell/a+b', 'Shell', '/shell', 'live', 'shell'],
  ['/library', 'Library', '/', 'library', 'library'],
  ['/work/projects', 'Work', '/library', 'library', 'work-projects'],
  ['/work/products', 'Work', '/library', 'library', 'work-products'],
  ['/work/projects/ginu', 'Work', '/work/projects', 'library', 'work-project'],
  ['/work/products/relay', 'Work', '/work/products', 'library', 'work-product'],
  ['/work/projects/ginu/files/design', 'Work', '/work/projects/ginu', 'library', 'work-stage'],
  ['/memory', 'Memory', '/library', 'library', 'memory'],
  ['/more', 'More', '/', 'more', 'more-tab'],
  ['/settings', 'Settings', '/more', 'more', 'settings'],
  ['/settings/appearance', 'Appearance', '/settings', 'more', 'appearance'],
  ['/settings/voice', 'Voice', '/settings', 'more', 'voice'],
  ['/settings/shortcuts', 'Shortcuts', '/settings', 'more', 'shortcuts'],
  ['/settings/permissions', 'Permissions', '/settings', 'more', 'permissions'],
  ['/settings/profile', 'Profile', '/settings', 'more', 'profile'],
  ['/settings/connections', 'Connections', '/settings', 'more', 'connections'],
  ['/settings/engine', 'Engine', '/settings', 'more', 'engine'],
  ['/settings/data', 'Data', '/settings', 'more', 'settings-data'],
  ['/settings/updates', 'Updates', '/settings', 'more', 'updates'],
  ['/extensions', 'Extensions', '/settings', 'more', 'extensions'],
  ['/extensions/skills', 'Skills', '/settings', 'more', 'extensions-skills'],
  ['/extensions/settings', 'Extensions settings', '/settings', 'more', 'extensions-settings'],
  ['/extensions/vocabulary', 'Vocabulary', '/settings', 'more', 'extensions-vocabulary'],
  // area detail routes: title is the area's crumb leaf, back is the area list
  ['/extensions/skills/my-skill', 'my-skill', '/extensions/skills', 'more', 'extensions-skills'],
  ['/extensions/agents/new', 'new', '/extensions/agents', 'more', 'extensions-agents'],
  ['/extensions/triggers/nightly/runs', 'runs', '/extensions/triggers', 'more', 'extensions-triggers'],
  ['/extensions/workflows/flow/runs', 'runs', '/extensions/workflows', 'more', 'extensions-workflow-runs'],
  ['/extensions/workflows/flow/runs/flow%401794700276277', '14 Nov 23:51', '/extensions/workflows', 'more', 'extensions-workflow-runs'],
  ['/help', 'Help', '/more', 'more', 'help'],
  ['/help/getting-started', 'Help', '/help', 'more', 'help'],
  ['/attention', 'Attention', '/', null, 'attention'],
  ['/gate', '', null, null, null],
];

describe('phoneChromeFor — the §2.2 table', () => {
  it.each(ROWS)('%s', (path, title, parentTo, tab, infoSurface) => {
    expect(phoneChromeFor(path)).toEqual({ title, parentTo, tab, infoSurface });
  });

  it('ignores a trailing slash', () => {
    expect(phoneChromeFor('/live/')).toEqual(phoneChromeFor('/live'));
  });

  it('decodes a percent-encoded agent label', () => {
    expect(phoneChromeFor('/agents/a%20b').title).toBe('a b');
  });
});

describe('tab roots', () => {
  it('are exactly Home, Live, Library, Profile', () => {
    expect(TAB_ROOTS).toEqual(['/', '/live', '/library', '/more']);
    for (const r of TAB_ROOTS) expect(isTabRoot(r)).toBe(true);
  });
  it('are not inner pages', () => {
    for (const p of ['/agents', '/settings', '/attention', '/work/projects']) {
      expect(isTabRoot(p)).toBe(false);
    }
  });
  it('every tab root lights its own tab', () => {
    for (const r of TAB_ROOTS) expect(phoneChromeFor(r).tab).not.toBeNull();
  });
});

describe('titleCase', () => {
  it('capitalises the first letter only', () => {
    expect(titleCase('appearance')).toBe('Appearance');
    expect(titleCase('')).toBe('');
  });
});
