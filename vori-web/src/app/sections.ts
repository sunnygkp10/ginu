/**
 * Sections with children (secondary-nav brief, block 10o): a per-section
 * manifest, the one source the rail (forced icon form), the child column,
 * the routes, the crumbs and the phone index all read. Adding a child
 * here is the whole job of adding one.
 */

import {
  ArrowDownToLine, AudioLines, BookOpen, Bot, Box, Cable, Cpu,
  Database, FolderKanban, Keyboard, Languages, LayoutTemplate, Palette, Plug,
  ShieldCheck, SlidersHorizontal, UserRound, Workflow, Zap, type LucideIcon,
} from 'lucide-react';

export interface ChildEntry {
  key: string;
  label: string;
  desc: string;
  /** lucide, drawn at the rail's 16px / 1.5 — same family as the rail */
  icon: LucideIcon;
  /** the phone's Settings list groups its rows You / Ginu (mobile nav v2 E1);
   *  `phoneRank` orders a row inside its group where that differs from the
   *  desktop column's order. Settings children only. `profile` has no phone
   *  group on purpose: the More tab's first row is the door to it, and a
   *  phone must not offer it twice. */
  phoneGroup?: 'you' | 'ginu';
  phoneRank?: number;
}

export interface ChildSection {
  /** first path segment */
  section: string;
  label: string;
  /** the route prefix children hang off */
  base: string;
  children: ChildEntry[];
  /** rows that live in the section's column and phone index but are not
   *  "areas": the overview, its card count and `children` consumers stay at
   *  the real children. Extensions: vocabulary and its settings. */
  extras?: ChildEntry[];
}

/** a section's column rows: its children, then its extras */
export function allChildren(s: ChildSection): ChildEntry[] {
  return s.extras ? [...s.children, ...s.extras] : s.children;
}

export const CHILD_SECTIONS: ChildSection[] = [
  {
    // D14: one nav entry, Work, with two children — a product is not a
    // kind of project, and a project can stand alone
    section: 'work', label: 'Work', base: '/work',
    children: [
      { key: 'products', label: 'products', desc: 'what the team owns', icon: Box },
      { key: 'projects', label: 'projects', desc: 'efforts, weeks to months', icon: FolderKanban },
    ],
  },
  {
    section: 'settings', label: 'Settings', base: '/settings',
    children: [
      { key: 'appearance', label: 'appearance', desc: 'theme, fonts, motion', icon: Palette, phoneGroup: 'you', phoneRank: 1 },
      { key: 'voice', label: 'voice', desc: 'voices, speech, wake word', icon: AudioLines, phoneGroup: 'you', phoneRank: 2 },
      { key: 'shortcuts', label: 'shortcuts', desc: 'keyboard shortcuts, rebind', icon: Keyboard, phoneGroup: 'you', phoneRank: 3 },
      { key: 'permissions', label: 'permissions', desc: 'baselines and grants', icon: ShieldCheck, phoneGroup: 'ginu', phoneRank: 0 },
      { key: 'profile', label: 'profile', desc: 'name, role, timezone', icon: UserRound },
      { key: 'connections', label: 'connections', desc: 'machines, remote access', icon: Cable, phoneGroup: 'ginu', phoneRank: 1 },
      { key: 'engine', label: 'engine', desc: 'models, workers, diagnostics', icon: Cpu, phoneGroup: 'ginu', phoneRank: 2 },
      // onboarding design §12.2: the gate's own choices, kept reachable —
      // usage reporting, the accepted agreement, context import, seeding.
      { key: 'data', label: 'data', desc: 'reporting, agreement, import', icon: Database, phoneGroup: 'ginu', phoneRank: 3 },
      // updates-and-distribution §4.2: the detail surface behind the
      // top-bar chip. Last in the group, because it is the one entry you
      // arrive at from somewhere else rather than go looking for.
      { key: 'updates', label: 'updates', desc: 'version, release notes', icon: ArrowDownToLine, phoneGroup: 'ginu', phoneRank: 4 },
    ],
  },
  {
    section: 'extensions', label: 'Extensions', base: '/extensions',
    children: [
      { key: 'agents', label: 'agents', desc: 'definitions and routing', icon: Bot },
      { key: 'skills', label: 'skills', desc: 'how work is done here', icon: BookOpen },
      { key: 'triggers', label: 'triggers', desc: 'schedules and hooks', icon: Zap },
      { key: 'surfaces', label: 'surfaces', desc: 'scratchpad renderers', icon: LayoutTemplate },
      { key: 'integrations', label: 'integrations', desc: 'MCP servers', icon: Plug },
      { key: 'workflows', label: 'workflows', desc: 'the repetitive job, written down once', icon: Workflow },
    ],
    extras: [
      { key: 'vocabulary', label: 'vocabulary', desc: 'terms Ginu should know', icon: Languages },
      { key: 'settings', label: 'extensions settings', desc: 'packs, updates, schema', icon: SlidersHorizontal },
    ],
  },
];

/** the child-bearing section this path is in, or null */
export function childSectionFor(pathname: string): ChildSection | null {
  const first = pathname.split('/')[1] || '';
  return CHILD_SECTIONS.find((s) => s.section === first) ?? null;
}

/** the active child key of a path inside a child section ('' at the base) */
export function childKeyFor(pathname: string): string {
  return pathname.split('/')[2] || '';
}

/**
 * Motion rule 4 for the child column: a change committed from the
 * keyboard (Enter on a row) applies instantly — the bar lands, the
 * content swaps without a fade. Stamped on the keydown, read by the
 * marker and the within-section crossfade in the same tick.
 */
let keyboardAt = 0;
export function markKeyboardNav(): void {
  keyboardAt = performance.now();
}
export function recentKeyboardNav(): boolean {
  return performance.now() - keyboardAt < 500;
}
