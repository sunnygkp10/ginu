/**
 * Info panel copy, by surface key. Source of truth for the WORDS is
 * docs/info-panel-copy.md (checked against the code once, by hand, per
 * entry) — this file is the typed, importable form of that doc, not an
 * independent rewrite.
 *
 * Why hand-maintained rather than parsed at runtime or emitted by a
 * generator: the doc is prose written for a human reviewer first (route
 * notes, an "Open questions" section, editorial asides) and panel copy
 * second, so a generator would need to encode which parts of each
 * section count as shippable copy — exactly the judgment call this repo
 * already keeps out of build tooling (see vori-types/generate.py's own
 * comment on why its types are hand-authored, not derived from the
 * untyped Python side). A runtime parse of a markdown file also means
 * shipping the doc's editorial sections to the client and re-parsing on
 * every render for no benefit.
 *
 * Staying in step: `pnpm --filter vori-web lint` runs
 * scripts/lint-info-panel-content.mjs, which re-extracts each entry
 * below from docs/info-panel-copy.md and fails the build the moment a
 * title or body here drifts from the doc — the same stale-check pattern
 * vori-types/generate.py uses for schema.py vs schema.ts. Add a surface
 * here only once it has a real ⓘ in the app (every entry below is wired
 * to an InfoIcon that ships; wiring a new surface later means adding its
 * entry here from the matching doc section, adding the heading to the
 * map in scripts/info-panel-surfaces.mjs, and letting the lint confirm
 * the copy).
 *
 * The three surfaces under Extensions (skills, surfaces, agents) are the
 * exception: each is a self-contained area registered in
 * `../extensions/areas/`, and its info-panel key + entry lives in that
 * area's own file rather than here — this file only merges the registry
 * in, so those three never need a hand edit here at all.
 */

import { AREAS } from '../extensions/areas';

export type CoreInfoSurface =
  | 'work-projects' | 'work-products' | 'work-project' | 'work-product' | 'work-stage' | 'agents' | 'tasks' | 'backlog' | 'tasks-history' | 'commands' | 'scratchpad' | 'appearance' | 'memory'
  | 'engine' | 'updates' | 'shell' | 'home' | 'search' | 'remote' | 'settings' | 'connections' | 'machine' | 'extensions'
  | 'extensions-settings' | 'extensions-vocabulary' | 'extensions-workflow-runs'
  // onboarding design §12.3
  | 'onboarding-gate' | 'onboarding-prereqs' | 'onboarding-engine' | 'onboarding-import' | 'onboarding-finish'
  | 'settings-data' | 'shortcuts' | 'permissions' | 'profile' | 'voice' | 'feedback'
  // in-app help design §7
  | 'help'
  // phone layout v2 C5, C6
  | 'attention' | 'more-tab' | 'live' | 'library'
  // vscode extension design §5, T16
  | 'vscode-chat';

export type AreaInfoSurface = (typeof AREAS)[number]['infoSurface'];

export type InfoSurface = CoreInfoSurface | AreaInfoSurface;

export interface InfoEntry {
  title: string;
  markdown: string;
}

const CORE_INFO_CONTENT: Record<CoreInfoSurface, InfoEntry> = {
  library: {
    title: 'Library',
    markdown: `Two cards for what Ginu holds for you. Tap one to open it.

- **Work** shows the project active for voice and its progress.
- **Memory** shows how many notes Ginu holds and the dreamer's state.
- Weekly counts and the newest notes arrive a moment later.
- Bars stand in until a card's data arrives.`,
  },
  live: {
    title: 'Live',
    markdown: `Three cards that tell you whether you need to go in.

- **Agents** counts runs going now, with engine, model and time.
- **Tasks** leads with how many are blocked on a question.
- **Shell** counts open shells and whether each is busy.
- The badge on **Live** counts only what waits on you.`,
  },
  'more-tab': {
    title: 'More',
    markdown: `Your account, this session and the rest of the app, on a phone.

- The top row is you; it opens **Settings › Profile**.
- **This session** switches machines or resyncs.
- **Remote session** shows time left and **Disconnect**, while connected.
- **Settings** holds everything else. A dot on **More** means an update.`,
  },
  attention: {
    title: 'Attention',
    markdown: `Actions only you can take, most urgent first.

- **Approve** or **Deny** answers a permission ask.
- **Open** goes to the source; **Mark handled** closes it.
- **Snooze** hides a card for an hour; **Not needed** drops it.
- **Closed for you** lists what Ginu settled in the last day.`,
  },
  help: {
    title: 'Help',
    markdown: `Ginu's guide, kept on this computer so it works offline.

- Type in the filter to narrow the list.
- Open an article for its steps, an example and notes.
- **Ask Ginu** on an article asks about it in the conversation.
- The tour, shortcuts, bug reports and what's new sit above the list.`,
  },
  'vscode-chat': {
    title: 'VS Code chat',
    markdown: `Talk to Ginu about this folder. It edits your real files on your branch.

- **Enter** sends, **Shift+Enter** adds a line, **Stop** interrupts.
- Tabs are separate chats; a dot means one needs you.
- The footer's model menu has **Auto**, which picks per message.
- Replies render as markdown; paths open at their line.
- Say "tell VS Code…" to send spoken work here.`,
  },
  feedback: {
    title: 'Report a bug or ask for something',
    markdown: `Send a bug report, a feature request or feedback.

- A bug report can attach the last 30 minutes of log.
- Ginu removes personal details and shows you the exact text first.
- Signed out, you can add an optional email for a reply.
- The receipt reads **Queued** until delivery, then **Sent**.`,
  },
  shortcuts: {
    title: 'Shortcuts',
    markdown: `Every keyboard shortcut in Ginu, and where to change them.

- Grouped by where they work, from **Everywhere** to **Video player**.
- **Edit**, press the keys, then **Save**. It applies at once.
- Ginu refuses a key already taken there, or reserved by the system or shell.
- **Reset** restores a default. **Fixed** ones can't change.`,
  },
  permissions: {
    title: 'Permissions',
    markdown: `How much Ginu may do without asking you. It starts on **Full auto**.

- **Full auto**: Ginu also judges what its workers may do.
- **Edit automatically**: work inside the project runs; anything outside asks.
- **Ask**: every change asks first. **Read only**: no changes.
- **Always asks** lists what reaches you in every mode.`,
  },
  profile: {
    title: 'Profile',
    markdown: `What Ginu knows about you, your account and how much you use it.

- Point at a detail for **Edit** and **Delete**. Its tag says who added it.
- Sign-in is optional; it lets Ginu email you about a report.
- **Usage** charts the last 30 days, from this computer only.
- **Ask me by voice** lets Ginu ask for missing details.`,
  },
  voice: {
    title: 'Voice',
    markdown: `How Ginu sounds, how it listens, and which devices it uses.

- **Speaking**: one of eleven voices, plus speed and tone.
- **Listening**: **Patience** sets how long Ginu waits for you to finish.
- **Owner detection** answers only your recorded voice.
- **Devices**: microphone, speaker and an echo check.`,
  },
  home: {
    title: 'Home',
    markdown: `Talk to Ginu, or type in the box under the conversation.

- Type \`/\` for commands; **Shift+Enter** adds a line.
- **Mute** the speaker to read replies, the mic to stop listening.
- **Pause** holds the conversation; tasks run on.
- The **ghost** is incognito: nothing saved.
- On a phone, the strip shows state and buttons; ⓘ is in the top bar.`,
  },
  search: {
    title: 'Search',
    markdown: `Finds exact words in everything Ginu keeps on this machine.

- Results are grouped by where they came from. Pick one to go there.
- Put words in quotes to match a phrase.
- Older conversations, files and memory fill in a moment later.
- **Memory** has its own search, by meaning.`,
  },
  'onboarding-gate': {
    title: 'Onboarding — Agreement',
    markdown: `The first screen, before anything is downloaded, recorded or heard.

- Read the terms and the privacy notice in one scroll.
- **Send basic usage reports** starts on. Turn it off here to send nothing.
- **Accept and continue** waits for the checkbox.
- **Decline and quit** leaves only a record that you said no.`,
  },
  'onboarding-prereqs': {
    title: 'Onboarding — Prerequisites',
    markdown: `What Ginu needs on this machine, checked each time this screen opens.

- **git** is required. Without tmux, only the Shell section is off.
- Ginu needs one **Supported CLI**, installed and signed in.
- **Sign in** opens that CLI's own login; Ginu never sees it.
- **Re-check** runs everything again, with no restart.`,
  },
  'onboarding-engine': {
    title: 'Onboarding — Engine',
    markdown: `Which CLI Ginu talks through. You can change it later in Settings.

- Every detected CLI is listed with its status.
- **Talk through** offers only the ones Ginu can drive.
- A signed-out CLI gets its own **sign in**.
- **Continue** always moves on, even with none picked.`,
  },
  'onboarding-import': {
    title: 'Onboarding — Import',
    markdown: `Brings in instructions and memory another CLI already holds.

- Name project folders to include their own instructions.
- **Scan** shows what it found and where each would land.
- Nothing is imported unless you choose **Import selected**.
- It never reads credentials or chat transcripts.`,
  },
  'onboarding-finish': {
    title: 'Onboarding — Finish',
    markdown: `The last step. Ginu is ready, and silent until you start.

- Nothing speaks until you press **Start conversation** on Home.
- **Ask me a few questions by voice later** lets Ginu learn your basics.
- **Skip** leaves that for **Settings › Profile**.`,
  },
  'work-projects': {
    title: 'Projects',
    markdown: `A project is one effort, alone or under a product.

- Cards show status and task progress, most recently touched first.
- Filter by **Product** or by status. **Finished** holds complete and cancelled work.
- **Archived** projects have their own filter.
- **New project** asks for a name, the problem and a product, or none.`,
  },
  'work-products': {
    title: 'Products',
    markdown: `A product is what your team keeps owning: repositories, resources and guidelines.

- A product page doesn't list projects. **See related projects** shows only its efforts.
- **New product** creates one.
- Archived products stay hidden until you choose **Show archived**.`,
  },
  'work-product': {
    title: 'Product',
    markdown: `One product: where its code lives and how to work on it.

- **Repositories & resources** groups repos, packages and docs by kind.
- A repository is a remote address; Ginu finds your local clone.
- **How to work on it** holds build steps, guidelines and connected tools.
- **Decisions & conventions** lists what Ginu has recorded here.
- **…** edits notes, archives or deletes.`,
  },
  'work-project': {
    title: 'Project',
    markdown: `One project: its brief, its stage files and its tasks.

- **Make active for voice** makes this the project Ginu talks about.
- Stage files are optional; **Add a stage file** creates a missing one.
- **Accept** a tasks file to put its tasks on the board.
- **Run next** hands Ginu the first queued task.
- Only **Delete** removes files.`,
  },
  'work-stage': {
    title: 'Stage file',
    markdown: `One stage file of a project, to read, edit or accept.

- **Edit** it and save, or **Accept** it when it is right.
- If Ginu has it open for review in the scratchpad, finish there first.
- Every save is one vault commit, so you can revert it from history.`,
  },
  agents: {
    title: 'Agents',
    markdown: `The background work Ginu has started, each with its live terminal.

- The top line names the engine, model, role and run time.
- Type in a card's box to redirect that agent mid-run.
- **Live** shows running agents. Finished runs move to **Archive** after 72 hours.
- Drag the seam between cards to resize; double-click it to even them.`,
  },
  tasks: {
    title: 'Tasks',
    markdown: `Work in motion. Queued work is in **Backlog**; closed work is in **History**.

- **Filter** narrows by project and category.
- **Next up** is each active project's next task.
- **Blocked** means an agent is waiting on you.
- **Review** is finished work waiting for you; a dot means unopened.
- **Orphaned** means the task died with Ginu; open it to resume.`,
  },
  backlog: {
    title: 'Backlog',
    markdown: `Every queued task and reminder, filed by project.

- Search, or open **Filter** for project, type, category and order.
- Click an item to open it beside the list; close returns you.
- **Run next** asks Ginu to start the folder's first ready task, once you confirm.
- Dragging into order needs the **Folder order** sort and no filters.`,
  },
  'tasks-history': {
    title: 'History',
    markdown: `Every closed task, newest first, ticked reminders included.

- **Status** says how it ended and where the work went.
- **Filter** by project, category or status.
- Click a row to read the result and open its log or review.`,
  },
  shell: {
    title: 'Shell',
    markdown: `Your terminals on the Ginu host. They keep running when you leave or restart Ginu.

- **+** starts a shell in the focused pane. Ginu never starts one for you.
- Choose up to four **columns**; extra shells wrap into rows.
- **×** closes a pane but leaves the shell running.
- **⋯** renames, groups, restarts or ends a shell.`,
  },
  scratchpad: {
    title: 'Scratchpad',
    markdown: `A side panel for anything too big to say: diagrams, reviews, tables, pages.

- It shows one thing at a time; a new push replaces it.
- **Copy** gives the source, not the rendered view.
- A code review waits for **Accept**, **Abandon** or **Not now**. Nothing merges by itself.
- Click a diagram or image to open it full screen.`,
  },
  settings: {
    title: 'Settings',
    markdown: `Every setting on a phone, in one list of three groups.

- **You**: appearance, voice and shortcuts.
- **Ginu**: permissions, connections, engine, data and updates.
- **Extensions**: the six areas, vocabulary and their settings.
- A tag on **Updates** means a new version is ready.`,
  },
  appearance: {
    title: 'Appearance',
    markdown: `How Ginu looks. Changes apply at once and are kept.

- **Theme** is **Light**, **Dark** or **System**, plus one of six accents.
- **Text size** scales all text together, from 85% to 130%.
- **Living mark** shows running tasks as **Orbital** or **Rack**.
- **Show labels** off leaves the side navigation as icons only.`,
  },
  engine: {
    title: 'Engine',
    markdown: `Which CLI and models run your conversation and its work.

- **CLI** picks the platform. A banner tracks a switch until the new engine is live.
- Picking a model pins it; **unpin** hands it back to Ginu.
- **Workers** sets how many run at once, and on which engine.
- **Rules** says how the conversation should work. **Diagnostics** checks this machine.`,
  },
  updates: {
    title: 'Updates',
    markdown: `Which version you run, and whether a newer one is ready.

- **Check now** asks for a new version and shows the result.
- Nothing installs without you unless you turn on automatic install.
- **Install now**, then **Restart now**. A running session is never swapped.
- **Dismiss this version** hides it until the next one.`,
  },
  memory: {
    title: 'Memory',
    markdown: `What Ginu has learned about you, as files in a git-backed vault.

- **Notes** are filed by topic; **(assumed)** is unconfirmed.
- **Forget note** deletes after a second click.
- **Sessions** and **Dreamer** list by day.
- Opening an item reads it beside the list; **×** closes.
- Lists page 20 at a time.
- Search matches meaning.`,
  },
  commands: {
    title: 'Commands',
    markdown: `Every Ginu command, from the message box. Type \`/\` to open the list.

- **↑↓** moves, **Tab** completes a name, **Enter** runs, **Esc** clears.
- Each command's description sits beside its name.
- Output shows above the box, clears itself after a few seconds, and **×** closes it sooner.
- A dot marks a heavier command. Ginu must ask you before running one itself.`,
  },
  remote: {
    title: 'Remote',
    markdown: `This chip lights while a phone is connected and driving the session.

- Hover or tap it for the phone's mode and the time left.
- A brief signal drop reconnects by itself; the session stays open.
- **relay degraded** means the connection itself is unwell.
- Start remote access in **Settings › Connections**.`,
  },
  connections: {
    title: 'Connections',
    markdown: `Pair a phone to this session, and switch between saved machines.

- **Open connection** opens a pairing window, 30 minutes to 12 hours.
- Scan its QR code with your phone.
- **Extend** adds time; **Disconnect** asks you to type \`confirm\`.
- On a computer, **Saved machines** switches this page to another machine.`,
  },
  machine: {
    title: 'Machine',
    markdown: `Which machine this page is connected to.

- The dot is green while updates arrive, red when they stop.
- Click the name to switch to a saved machine; the page reloads.
- **resync** fetches everything again without touching your conversation.
- Add machines in **Settings › Connections**.`,
  },
  extensions: {
    title: 'Extensions',
    markdown: `Teach Ginu your world: agents, skills, triggers, integrations, workflows and surfaces.

- Each card counts what you have in that area.
- A line appears when items changed or updates wait, and links to review them.
- The character count is what Extensions adds to every prompt.
- **Export pack** and **Install pack** move items as a bundle.`,
  },
  'extensions-settings': {
    title: 'Extensions — Settings',
    markdown: `Packs, updates and format upgrades for your extensions.

- **Packs**: install from a file, pasted text or a URL.
- Auto-update is off by default; Ginu tells you and waits.
- Auto-migrate is on: it brings your items to the current format.
- **Modified items** lists hand edits, with **View diff** and **Revert to source**.`,
  },
  'extensions-vocabulary': {
    title: 'Vocabulary',
    markdown: `Words Ginu should hear and say right: product names, people, jargon.

- **written** is the spelling; **spoken** is how to say it.
- **hear** lists what the transcriber gets wrong; Ginu corrects it.
- The **budget strip** shows how many entries fit today.
- A dropped entry is named, with a way to raise its priority.`,
  },
  'extensions-workflow-runs': {
    title: 'Workflow runs',
    markdown: `Every run of this workflow, newest first, and what each did.

- A run still going is pinned first.
- Open a run for its steps, timings and one-line verdicts.
- **Timeline** and **Graph** switch views of the same run.
- **Waiting for the merge** means another branch holds the lock.`,
  },
  'settings-data': {
    title: 'Settings — Data',
    markdown: `Your reporting choice, your agreement and imports, after first run.

- **Send basic usage reports** off stops new reports at once.
- **What is sent and why** opens exactly what a report holds.
- **Read again** reopens the exact terms you accepted.
- **Import context…** brings in another CLI's instructions and memory.
- Each past import can be reverted here.`,
  },
};

/**
 * Lazy, for the same reason `crumbs.tsx`'s `crumbRoutes()` is: `AREAS` is
 * only reachable from this module through a genuine cycle (an area's own
 * detail screen imports `InfoIcon`, which imports this file, and an area
 * file is one of AREAS's own dependencies) — a top-level
 * `const AREA_INFO_CONTENT = Object.fromEntries(AREAS.map(...))` reads
 * `AREAS` while `areas/index.ts` is still mid-evaluation on some import
 * orderings, throwing "Cannot access 'AREAS' before initialization"
 * (reproduced in both `vite dev` and the production Rollup bundle).
 * Reading `AREAS` lazily, the first time a screen actually opens an
 * InfoIcon, happens well after the whole module graph has finished
 * loading, so the binding is always initialized by then.
 */
let _infoContent: Record<InfoSurface, InfoEntry> | null = null;
export function infoContent(): Record<InfoSurface, InfoEntry> {
  if (!_infoContent) {
    const areaContent = Object.fromEntries(
      AREAS.map((area) => [area.infoSurface, area.info]),
    ) as Record<AreaInfoSurface, InfoEntry>;
    _infoContent = { ...CORE_INFO_CONTENT, ...areaContent };
  }
  return _infoContent;
}
