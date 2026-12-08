# Info panel copy

The words in every ⓘ panel (TITLE + markdown BODY), one entry per surface.
`vori-web/scripts/lint-info-panel-content.mjs` holds each entry here equal to
its copy in the app.

### How a panel is written

`pnpm lint` enforces the 60-word ceiling.
What a panel can't hold goes in its guide article, as a section with id
`panel-<surface key>` in `vori-site/src/content/guide-lessons.mjs`; the guide,
`taskctl help surface <key>` and Ask Ginu all read it from there.

- **60 words, counted as rendered text.** A ceiling, not a target; most land
  at 35–55. If a screen needs more, its guide article carries the rest.
- **Lead:** one sentence, at most 15 words, saying what the screen is for.
  It is also what the tour speaks aloud, so it must stand alone said out loud.
- **Then 3–5 bullets,** one thought each, about one line. Pick what a person
  can't see by looking: what a state means, what a control does that its
  label doesn't say. Skip what the screen already labels.
- **Bold** marks a word the reader will look for on screen, a label or a
  control, and usually opens its bullet. Never emphasis. Two per bullet at most.
- **Inline code** only for something typed: `/`, a shortcut.
- **No headings in the body** (the panel title is the heading), no tables,
  no diagrams, no italics for asides.
- **Plain voice.** Short words, present tense, "you". No "simply", no
  "seamlessly", no em-dash asides, no restating the title.
- **Only what works today,** checked against the code.

The desktop panel is `max(480px, 35vw)` wide (504px at 1440), about 70
characters a line; a phone shows it full width.

---

## Projects

**Title:** Projects

**Body:**

A project is one effort, alone or under a product.

- Cards show status and task progress, most recently touched first.
- Filter by **Product** or by status. **Finished** holds complete and cancelled work.
- **Archived** projects have their own filter.
- **New project** asks for a name, the problem and a product, or none.

---

## Products

**Title:** Products

**Body:**

A product is what your team keeps owning: repositories, resources and guidelines.

- A product page doesn't list projects. **See related projects** shows only its efforts.
- **New product** creates one.
- Archived products stay hidden until you choose **Show archived**.

---

## Product

**Title:** Product

**Body:**

One product: where its code lives and how to work on it.

- **Repositories & resources** groups repos, packages and docs by kind.
- A repository is a remote address; Ginu finds your local clone.
- **How to work on it** holds build steps, guidelines and connected tools.
- **Decisions & conventions** lists what Ginu has recorded here.
- **…** edits notes, archives or deletes.

---

## Project

**Title:** Project

**Body:**

One project: its brief, its stage files and its tasks.

- **Make active for voice** makes this the project Ginu talks about.
- Stage files are optional; **Add a stage file** creates a missing one.
- **Accept** a tasks file to put its tasks on the board.
- **Run next** hands Ginu the first queued task.
- Only **Delete** removes files.

---

## Stage file

**Title:** Stage file

**Body:**

One stage file of a project, to read, edit or accept.

- **Edit** it and save, or **Accept** it when it is right.
- If Ginu has it open for review in the scratchpad, finish there first.
- Every save is one vault commit, so you can revert it from history.

---

## Agents

**Title:** Agents

**Body:**

The background work Ginu has started, each with its live terminal.

- The top line names the engine, model, role and run time.
- Type in a card's box to redirect that agent mid-run.
- **Live** shows running agents. Finished runs move to **Archive** after 72 hours.
- Drag the seam between cards to resize; double-click it to even them.

---

## Tasks

**Title:** Tasks

**Body:**

Work in motion. Queued work is in **Backlog**; closed work is in **History**.

- **Filter** narrows by project and category.
- **Next up** is each active project's next task.
- **Blocked** means an agent is waiting on you.
- **Review** is finished work waiting for you; a dot means unopened.
- **Orphaned** means the task died with Ginu; open it to resume.

---

## Backlog

**Title:** Backlog

**Body:**

Every queued task and reminder, filed by project.

- Search, or open **Filter** for project, type, category and order.
- Click an item to open it beside the list; close returns you.
- **Run next** asks Ginu to start the folder's first ready task, once you confirm.
- Dragging into order needs the **Folder order** sort and no filters.

---

## History

**Title:** History

**Body:**

Every closed task, newest first, ticked reminders included.

- **Status** says how it ended and where the work went.
- **Filter** by project, category or status.
- Click a row to read the result and open its log or review.

---

## Home

**Title:** Home

**Body:**

Talk to Ginu, or type in the box under the conversation.

- Type `/` for commands; **Shift+Enter** adds a line.
- **Mute** the speaker to read replies, the mic to stop listening.
- **Pause** holds the conversation; tasks run on.
- The **ghost** is incognito: nothing saved.
- On a phone, the strip shows state and buttons; ⓘ is in the top bar.

---

## Search

**Title:** Search

**Body:**

Finds exact words in everything Ginu keeps on this machine.

- Results are grouped by where they came from. Pick one to go there.
- Put words in quotes to match a phrase.
- Older conversations, files and memory fill in a moment later.
- **Memory** has its own search, by meaning.

---

## VS Code chat

**Title:** VS Code chat

**Body:**

Talk to Ginu about this folder. It edits your real files on your branch.

- **Enter** sends, **Shift+Enter** adds a line, **Stop** interrupts.
- Tabs are separate chats; a dot means one needs you.
- The footer's model menu has **Auto**, which picks per message.
- Replies render as markdown; paths open at their line.
- Say "tell VS Code…" to send spoken work here.

---

## Onboarding — Agreement

**Title:** Onboarding — Agreement

**Body:**

The first screen, before anything is downloaded, recorded or heard.

- Read the terms and the privacy notice in one scroll.
- **Send basic usage reports** starts on. Turn it off here to send nothing.
- **Accept and continue** waits for the checkbox.
- **Decline and quit** leaves only a record that you said no.

---

## Onboarding — Prerequisites

**Title:** Onboarding — Prerequisites

**Body:**

What Ginu needs on this machine, checked each time this screen opens.

- **git** is required. Without tmux, only the Shell section is off.
- Ginu needs one **Supported CLI**, installed and signed in.
- **Sign in** opens that CLI's own login; Ginu never sees it.
- **Re-check** runs everything again, with no restart.

---

## Onboarding — Engine

**Title:** Onboarding — Engine

**Body:**

Which CLI Ginu talks through. You can change it later in Settings.

- Every detected CLI is listed with its status.
- **Talk through** offers only the ones Ginu can drive.
- A signed-out CLI gets its own **sign in**.
- **Continue** always moves on, even with none picked.

---

## Onboarding — Import

**Title:** Onboarding — Import

**Body:**

Brings in instructions and memory another CLI already holds.

- Name project folders to include their own instructions.
- **Scan** shows what it found and where each would land.
- Nothing is imported unless you choose **Import selected**.
- It never reads credentials or chat transcripts.

---

## Onboarding — Finish

**Title:** Onboarding — Finish

**Body:**

The last step. Ginu is ready, and silent until you start.

- Nothing speaks until you press **Start conversation** on Home.
- **Ask me a few questions by voice later** lets Ginu learn your basics.
- **Skip** leaves that for **Settings › Profile**.

---

## Shell

**Title:** Shell

**Body:**

Your terminals on the Ginu host. They keep running when you leave or restart Ginu.

- **+** starts a shell in the focused pane. Ginu never starts one for you.
- Choose up to four **columns**; extra shells wrap into rows.
- **×** closes a pane but leaves the shell running.
- **⋯** renames, groups, restarts or ends a shell.

---

## Memory

**Title:** Memory

**Body:**

What Ginu has learned about you, as files in a git-backed vault.

- **Notes** are filed by topic; **(assumed)** is unconfirmed.
- **Forget note** deletes after a second click.
- **Sessions** and **Dreamer** list by day.
- Opening an item reads it beside the list; **×** closes.
- Lists page 20 at a time.
- Search matches meaning.

---

## Extensions

**Title:** Extensions

**Body:**

Teach Ginu your world: agents, skills, triggers, integrations, workflows and surfaces.

- Each card counts what you have in that area.
- A line appears when items changed or updates wait, and links to review them.
- The character count is what Extensions adds to every prompt.
- **Export pack** and **Install pack** move items as a bundle.

---

## Extensions — Settings

**Title:** Extensions — Settings

**Body:**

Packs, updates and format upgrades for your extensions.

- **Packs**: install from a file, pasted text or a URL.
- Auto-update is off by default; Ginu tells you and waits.
- Auto-migrate is on: it brings your items to the current format.
- **Modified items** lists hand edits, with **View diff** and **Revert to source**.

---

## Extensions — Vocabulary

**Title:** Vocabulary

**Body:**

Words Ginu should hear and say right: product names, people, jargon.

- **written** is the spelling; **spoken** is how to say it.
- **hear** lists what the transcriber gets wrong; Ginu corrects it.
- The **budget strip** shows how many entries fit today.
- A dropped entry is named, with a way to raise its priority.

---

## Skills

**Title:** Skills

**Body:**

Reusable procedures any agent can run, like how you deploy.

- Each row is a name and a use-when line, which decides when it is found.
- Badges show products, **modified**, **update available** or **paused**.
- The active project's skills come first.
- To create, edit or delete one, ask Ginu.

---

## Extensions — Surfaces

**Title:** Surfaces

**Body:**

Small named templates Ginu fills with data and shows in the scratchpad.

- You make and change one by talking to Ginu; there is no editor.
- The detail page shows the source above a live preview.
- The **designer** beside it refines one while the preview updates.
- A phone glyph or warning triangle flags a problem; neither blocks use.

---

## Extensions — Agents

**Title:** Agents

**Body:**

Roles a worker can take: instructions, tier, tools and when to use it.

- **Ginu's team** is six built-ins; you can rename and reword them.
- Only a `read_only` mandate is enforced by the permission gate.
- **Permissions ceiling** keeps one agent below your own mode.
- **Model override** gives one agent its own engine and model.

---

## Extensions — Triggers

**Title:** Triggers

**Body:**

Watch for something, check it cheaply, then act. You don't run them by hand.

- **when**: a schedule, a time, startup, a file change or a finished task.
- **then**: file a task, start a workflow, or call one verb.
- Each row says one thing: **Paused**, **Runs in 10h**, or **Failing**.
- **New trigger** creates one switched off unless you choose otherwise.

---

## Extensions — Integrations

**Title:** Integrations

**Body:**

Connections your agents can reach: an MCP server, or a command with a check.

- **+ new integration** asks for the kind first; it can't change later.
- A definition names credential **slots**, never values.
- Paste a secret into its slot on the detail page; it goes to the keychain.
- **Delete** removes the definition, never your keychain entries.

---

## Extensions — Workflows

**Title:** Workflows

**Body:**

A repeatable job, step by step, that can pause and resume.

- Each card shows what starts it, its steps and its last run.
- Open one for its canvas; click a step to read or edit it.
- **Run** starts it. **Pause** and **Stop the run** ask first.
- **Proposed by agents** holds workflows a task wrote for you.

---

## Extensions — Workflow runs

**Title:** Workflow runs

**Body:**

Every run of this workflow, newest first, and what each did.

- A run still going is pinned first.
- Open a run for its steps, timings and one-line verdicts.
- **Timeline** and **Graph** switch views of the same run.
- **Waiting for the merge** means another branch holds the lock.

---

## Attention panel

**Title:** Attention

**Body:**

Actions only you can take, most urgent first.

- **Approve** or **Deny** answers a permission ask.
- **Open** goes to the source; **Mark handled** closes it.
- **Snooze** hides a card for an hour; **Not needed** drops it.
- **Closed for you** lists what Ginu settled in the last day.

---

## Library tab

**Title:** Library

**Body:**

Two cards for what Ginu holds for you. Tap one to open it.

- **Work** shows the project active for voice and its progress.
- **Memory** shows how many notes Ginu holds and the dreamer's state.
- Weekly counts and the newest notes arrive a moment later.
- Bars stand in until a card's data arrives.

---

## Live tab

**Title:** Live

**Body:**

Three cards that tell you whether you need to go in.

- **Agents** counts runs going now, with engine, model and time.
- **Tasks** leads with how many are blocked on a question.
- **Shell** counts open shells and whether each is busy.
- The badge on **Live** counts only what waits on you.

---

## More tab

**Title:** More

**Body:**

Your account, this session and the rest of the app, on a phone.

- The top row is you; it opens **Settings › Profile**.
- **This session** switches machines or resyncs.
- **Remote session** shows time left and **Disconnect**, while connected.
- **Settings** holds everything else. A dot on **More** means an update.

---

## Scratchpad

**Title:** Scratchpad

**Body:**

A side panel for anything too big to say: diagrams, reviews, tables, pages.

- It shows one thing at a time; a new push replaces it.
- **Copy** gives the source, not the rendered view.
- A code review waits for **Accept**, **Abandon** or **Not now**. Nothing merges by itself.
- Click a diagram or image to open it full screen.

---

## Commands

**Title:** Commands

**Body:**

Every Ginu command, from the message box. Type `/` to open the list.

- **↑↓** moves, **Tab** completes a name, **Enter** runs, **Esc** clears.
- Each command's description sits beside its name.
- Output shows above the box, clears itself after a few seconds, and **×** closes it sooner.
- A dot marks a heavier command. Ginu must ask you before running one itself.

---

## Settings

**Title:** Settings

**Body:**

Every setting on a phone, in one list of three groups.

- **You**: appearance, voice and shortcuts.
- **Ginu**: permissions, connections, engine, data and updates.
- **Extensions**: the six areas, vocabulary and their settings.
- A tag on **Updates** means a new version is ready.

---

## Appearance

**Title:** Appearance

**Body:**

How Ginu looks. Changes apply at once and are kept.

- **Theme** is **Light**, **Dark** or **System**, plus one of six accents.
- **Text size** scales all text together, from 85% to 130%.
- **Living mark** shows running tasks as **Orbital** or **Rack**.
- **Show labels** off leaves the side navigation as icons only.

---

## Engine

**Title:** Engine

**Body:**

Which CLI and models run your conversation and its work.

- **CLI** picks the platform. A banner tracks a switch until the new engine is live.
- Picking a model pins it; **unpin** hands it back to Ginu.
- **Workers** sets how many run at once, and on which engine.
- **Rules** says how the conversation should work. **Diagnostics** checks this machine.

---

## Remote

**Title:** Remote

**Body:**

This chip lights while a phone is connected and driving the session.

- Hover or tap it for the phone's mode and the time left.
- A brief signal drop reconnects by itself; the session stays open.
- **relay degraded** means the connection itself is unwell.
- Start remote access in **Settings › Connections**.

---

## Updates

**Title:** Updates

**Body:**

Which version you run, and whether a newer one is ready.

- **Check now** asks for a new version and shows the result.
- Nothing installs without you unless you turn on automatic install.
- **Install now**, then **Restart now**. A running session is never swapped.
- **Dismiss this version** hides it until the next one.

---

## Connections

**Title:** Connections

**Body:**

Pair a phone to this session, and switch between saved machines.

- **Open connection** opens a pairing window, 30 minutes to 12 hours.
- Scan its QR code with your phone.
- **Extend** adds time; **Disconnect** asks you to type `confirm`.
- On a computer, **Saved machines** switches this page to another machine.

---

## Machine

**Title:** Machine

**Body:**

Which machine this page is connected to.

- The dot is green while updates arrive, red when they stop.
- Click the name to switch to a saved machine; the page reloads.
- **resync** fetches everything again without touching your conversation.
- Add machines in **Settings › Connections**.

---

## Settings — Data

**Title:** Settings — Data

**Body:**

Your reporting choice, your agreement and imports, after first run.

- **Send basic usage reports** off stops new reports at once.
- **What is sent and why** opens exactly what a report holds.
- **Read again** reopens the exact terms you accepted.
- **Import context…** brings in another CLI's instructions and memory.
- Each past import can be reverted here.

---

## Shortcuts

**Title:** Shortcuts

**Body:**

Every keyboard shortcut in Ginu, and where to change them.

- Grouped by where they work, from **Everywhere** to **Video player**.
- **Edit**, press the keys, then **Save**. It applies at once.
- Ginu refuses a key already taken there, or reserved by the system or shell.
- **Reset** restores a default. **Fixed** ones can't change.

---

## Permissions

**Title:** Permissions

**Body:**

How much Ginu may do without asking you. It starts on **Full auto**.

- **Full auto**: Ginu also judges what its workers may do.
- **Edit automatically**: work inside the project runs; anything outside asks.
- **Ask**: every change asks first. **Read only**: no changes.
- **Always asks** lists what reaches you in every mode.

---

## Profile

**Title:** Profile

**Body:**

What Ginu knows about you, your account and how much you use it.

- Point at a detail for **Edit** and **Delete**. Its tag says who added it.
- Sign-in is optional; it lets Ginu email you about a report.
- **Usage** charts the last 30 days, from this computer only.
- **Ask me by voice** lets Ginu ask for missing details.

---

## Feedback

**Title:** Report a bug or ask for something

**Body:**

Send a bug report, a feature request or feedback.

- A bug report can attach the last 30 minutes of log.
- Ginu removes personal details and shows you the exact text first.
- Signed out, you can add an optional email for a reply.
- The receipt reads **Queued** until delivery, then **Sent**.

---

## Voice

**Title:** Voice

**Body:**

How Ginu sounds, how it listens, and which devices it uses.

- **Speaking**: one of eleven voices, plus speed and tone.
- **Listening**: **Patience** sets how long Ginu waits for you to finish.
- **Owner detection** answers only your recorded voice.
- **Devices**: microphone, speaker and an echo check.

---

## Help

**Title:** Help

**Body:**

Ginu's guide, kept on this computer so it works offline.

- Type in the filter to narrow the list.
- Open an article for its steps, an example and notes.
- **Ask Ginu** on an article asks about it in the conversation.
- The tour, shortcuts, bug reports and what's new sit above the list.

---
