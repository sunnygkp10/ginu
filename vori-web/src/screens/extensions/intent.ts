/**
 * The six areas' tabs and their say-it/flyout copy — split out of
 * `ExtensionsScreen.tsx` (extlanding brief) so an area that goes live and
 * gets its own screen (Skills, `skillsui`) can still read its `INTENT`
 * entry without importing the generic per-tab screen that renders the
 * other five as `NotWired`.
 */

export const TABS = ['agents', 'skills', 'triggers', 'surfaces', 'integrations', 'workflows'] as const;
export type Tab = (typeof TABS)[number];

export const INTENT: Record<Tab, { say: string; footnote: string; paste?: string; flyout?: string }> = {
  agents: {
    say: '“make an agent that triages alarms”',
    footnote:
      'an agent definition is a markdown file in the vault: name, when-to-use clause, permissions and servers. the UI is the inspector, not a form-builder.',
    paste: 'paste a shared definition…',
    flyout:
      'An agent definition is a markdown file in the vault: a name, a when-to-use clause the router depends on, and the permissions and servers it may load. Creation is conversational; here you read, correct, export and import.',
  },
  skills: {
    say: '“here’s how we write tests on this team”',
    footnote:
      'a skill is prose the agents load through the CLI’s own skill mechanism; Ginu manages the files and never interprets them. projects reference skills; skills live here.',
    paste: 'paste a shared skill, or point at a repo: Ginu files it',
    flyout:
      'A skill file in the vault is a skill the agents load — how a workspace builds, how this team writes tests. Ginu manages the files; it never interprets them. Describe the way of working out loud and Ginu writes the markdown.',
  },
  triggers: {
    say: '“every morning, read Slack and file what I promised”',
    footnote:
      'tasks created by a trigger carry its name; "created N →" links to the board filtered to that trigger. the run log is the audit trail — nothing runs invisibly.',
    flyout:
      'A trigger names a condition and an agent. Cards created by a trigger carry the trigger name, so nothing runs invisibly.',
  },
  surfaces: {
    say: '“make a renderer for test results”',
    footnote:
      'an HTML/CSS template Ginu fills with data and shows in a sandboxed frame — no script can run. where it cannot express something, Ginu falls back to markdown: lose the polish, keep the content.',
    // this tab is live (task 24 surfaceui) — its own ⓘ reads
    // content.ts's `extensions-surfaces` entry instead of this ad hoc
    // flyout mechanism, which the other five tabs still use
  },
  integrations: {
    // `say` is deliberately UNUSED for this area: `IntegrationsList` prints
    // no hint, because there is no create/edit/delete door for an
    // integration on any surface — saying this sentence produced nothing.
    // It stays in the table only because every tab's entry has the field;
    // print it again when the create form exists, not before.
    say: '“connect Slack, read-only”',
    footnote:
      'agents consume MCP, Ginu does not: a dead server never blocks Ginu starting. if a server is missing, Ginu shows the exact command to run — you run it, Ginu installs nothing.',
    flyout:
      'Each row shows a server, its status as of last check, tool count and which agents use it. If a server is missing, Ginu shows the exact command to run — you run it.',
  },
  workflows: {
    say: '“every Friday, roll up the week’s closed tasks into a summary”',
    footnote:
      'a workflow is the repetitive job written down once: a resumable sequence of steps with its own state, run by Ginu’s own runner. open one for its graph and step detail, or its run history — nothing runs invisibly.',
    flyout:
      'A workflow strings steps together into one resumable job, with checkpoints where it needs you. Open one for the graph and each step’s detail, or its run history.',
  },
};
