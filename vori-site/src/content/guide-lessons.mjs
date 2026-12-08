// Website tutorial writing. The companion panel contract in guide.mjs verifies
// the app sources still exist; those sources are facts to check, not page copy.
export const lessons = {
 quickstart: {
  outcome:'Finish with one short, spoken exchange and one small task you can inspect.',
  before:'Have the Ginu app installed, an account for Claude Code, Codex or the Gemini CLI, and a project you are comfortable experimenting in. The first-run screens help with the rest.',
  example:{prompt:'What is in this project? Give me a short overview before changing anything.',result:'Read the answer on Home and listen to the spoken reply. This gives you a small, repeatable check of the microphone, selected agent and output device.'},
  check:'You can hear the answer, see its transcript and interrupt with a correction. If one of those fails, use Troubleshooting before handing over more work.',
  sections:[{id:'first-task',title:'Make the first task easy to review',body:['Choose a result you can recognise: an overview of a folder, a short note or an investigation with a clear question. Name what Ginu may change and what needs your approval.','A small first task lets you learn the controls without also learning a new codebase. Keep the transcript visible; it shows what Ginu heard when a name or request was unclear.']}],
 },
 conversation:{
  outcome:'Use speech, typing and interruption as one conversation rather than three modes.',before:'Complete the first-conversation lesson and keep a project active for voice.',
  example:{prompt:'Explain the next task. Wait—start with the risk, then the steps.',result:'The correction changes the direction of the reply. Read the transcript to check that Ginu heard the wording you intended.'},
  check:'Try the speaker mute and microphone mute separately. You should be able to choose whether Ginu speaks and whether it hears you.',
  sections:[{id:'conversation-controls',title:'Choose how to take part',body:['Speaker mute gives you text replies. Microphone mute stops Ginu hearing you. They are separate controls, so you can type a request and still hear its answer, or speak and read the reply.','Pause holds the conversation: nothing is heard, spoken or delivered while it is paused. Background work continues. Resume when you are ready to take part again.','Use the transcript to check an exact detail. When you know the action you want, type `/` in the composer to open Commands.'], link:{href:'/compare/claude-code-voice', label:'How this compares with Claude Code’s /voice'}}],
 },
 attention:{
  outcome:'Tell news you can ignore from a decision that is holding up work.',before:'Have one small task running, or one finished item you have not opened yet.',
  example:{prompt:'What needs a decision from me?',result:'Open the item and read the proposed action. The useful question is what it changes and where — not whether a task has stopped, which tells you nothing about why.'},
  check:'You can name the waiting action, its target and what approving it would do. If any of the three is unclear, ask before approving.',
  sections:[{id:'decision',title:'Why it reaches you when it does',body:['None of this is a notification setting. Each piece of news is scored against the room — whether a turn is in flight, whether Ginu is already speaking, how long it has been quiet — and an agent cannot mark its own report urgent: it states facts, and a policy turns those facts into a number.','Something irreversible does the opposite of shouting. It waits for a genuine break and is put slowly, because a decision you cannot undo must never arrive as a yes-or-no question that a reflexive “yeah” could approve.','Refusing is as useful as approving when you say what the constraint is — a worker can work with a reason and can only stop with a bare no. Standing permissions decide which actions stop to ask at all, so review them in Settings when the kind of work you hand over changes.']}],
 },
 scratchpad:{
  outcome:'Look at something with Ginu while still talking about it.',before:'Have one concrete thing to show: a flow, a code change or a running agent.',
  example:{prompt:'Show me a diagram of this request flow in Scratchpad.',result:'The rendered diagram opens beside the conversation and stays there while you discuss it. Switch to Raw when the point you are making is about an exact source line.'},
  check:'You can move between the rendered and raw view, copy the source, and park a code review without losing it.',
  sections:[{id:'review-options',title:'One thing at a time, and three ways to end a review',body:['Scratchpad shows one item, and a new push replaces it. That is deliberate — it is a place to look at something with Ginu, not a shelf to accumulate things on — so copy anything you want to keep before showing the next one.','Accept, Abandon and Not now mean different things and none of them happen on their own. Not now parks the review as a chip above the pad: the chip reopens it, its × removes it, and a chip nobody returns to clears itself after a day. Closing Scratchpad sticks across a reload until something is pushed.','An agent’s terminal shown here has its own input and reaches the same worker as its card under Agents. Use it for that one agent; use the conversation for the work as a whole.']}],
 },
 commands:{
  outcome:'Run a direct action without leaving the conversation or opening a terminal.',before:'Open Home. Browsing the command menu needs nothing running.',
  example:{prompt:'Type /, then start typing the action you need.',result:'The menu filters as you type, with each command’s own description beside its name. Read the description before completing the name.'},
  check:'You can complete a name with Tab, clear the menu with Escape, and say what a command’s argument will act on before you press Enter.',
  sections:[{id:'arguments',title:'The name picks the action, the argument picks the target',body:['A command name chooses what runs; the argument decides what it runs against. The argument is the half worth reading twice, especially when the command changes a permission or removes information — the name alone will not tell you what is about to be affected.','A dot marks the heavier commands. You can run any of them yourself from here; the dot means Ginu has to check with you before running one on its own initiative. Output stays in the conversation, so the result sits beside the exchange that caused it.','The menu is generated from your installed build, so it is the authoritative list — a newer build can carry commands this guide has never mentioned, described in its own words.']}],
 },
 tasks:{
  outcome:'Follow one task from the queue to a result you have actually checked.',before:'Choose the relevant project in Work so the board is filtered to it.',
  example:{prompt:'Investigate why the audio test fails. Summarise the cause before changing code.',result:'The card appears on the board and moves as the worker does. Open its terminal for the live work, and read the reported result rather than inferring success from the card having stopped.'},
  check:'You can tell next up, running, blocked and done apart, and say why a stopped worker is not evidence that its task succeeded.',
  sections:[{id:'task-states',title:'A card is not the work',body:['The board shows what is in motion: **Next up** (the next task of each active project, plus loose tasks due this week), **Running**, **Blocked** and **Done** (work that closed in the last 24 hours). Running and Blocked mirror a process that actually exists, so a card is never dragged into or out of them. Cancelling is a deliberate click inside the card instead. The board can be a moment behind the process; it is never allowed to contradict it.','A card that stopped proves nothing on its own. Read the reported result, and for work that produced code, the status on the card: **Awaiting review** while the work is only on its own branch, **Merged to release** or **Merged to main** once it landed. Failures and cancellations stay flagged. Older work, ticked reminders included, is in **History**, which you can filter by project, category or status.','Ginu guesses a small **category** tag for each task, such as Personal, Work or Ginu. It is a label only; the task stays in its project. Change it in the task\u2019s details and your choice is kept.','Everything queued is in **Backlog**, one folder per project. Edit reaches a queued brief only; a running or finished card refuses and says why. Delete asks first, then drops the task for good; for a project task it also removes the line from the project\u2019s task list, and **Undo** brings it back. Neither touches a branch or a worktree. A branch that has fully merged has its worktree cleaned up in the background, separately.']}],
 },
 agents:{
  outcome:'Brief a worker, redirect it mid-run, and judge what it actually changed.',before:'Pick a project and decide, before you speak, what would count as done.',
  example:{prompt:'Investigate the failing test. Keep the change small, run the relevant check and explain the result.',result:'A worker spawns with its own worktree and branch. Its live terminal shows the real process; type into that terminal to change its direction without respawning it.'},
  check:'You have read the branch, not only the handover, and can say what was tested and what is still unfinished.',
  sections:[{id:'agent-review',title:'Write the brief like a handover',body:['Put the outcome, the scope and the limits into the brief itself. A worker that has to guess will guess wide, and the cheapest moment to say “ask me before publishing” is before it starts rather than once it already has.','While it runs, its terminal is the truth: the real process, not a report about it. Typing there redirects the work without respawning it, which is almost always faster than cancelling and rewriting the brief.','When it finishes, what you get is a short summary the worker wrote about itself. Read the branch when the work matters — a stopped worker is not a successful one, and a confident summary is not a reviewed diff.'], link:{href:'/run-claude-code-agents-by-voice', label:'A worked example: several agents at once, by voice'}}],
 },
 work:{
  outcome:'Tell a product from a project, and take one project as far as its task list.',before:'Choose one thing you own that will outlive this month, and one concrete effort inside it.',
  example:{prompt:'Make this project active for voice. What is the next action?',result:'The active-context indicator changes and the project’s constitution and note now sit above every turn you speak, so “this project” stops being ambiguous.'},
  check:'You can say what a product is, what a project is, which stage yours is on, and what accepting that stage would start.',
  sections:[{id:'project-stages',title:'Keeping the tree usable',body:['The point of the pair is that context outlives any one task. A product holds what stays true — the constitution, the repositories, the build instructions — and every project beneath it inherits that rather than restating it. Work that no product owns is an independent project, which is a normal thing to have rather than an untidy one.','An artifact is identified by what it is: a repository is its remote address, and where that repository sits on this particular machine is a separate mapping. So a repo can read “no local path · ask me” on a new laptop without anything being wrong, and two products naming the same repo keep their own answers.','Use Find work once the tree is past a glance — it searches names and briefs, history included, and completed or cancelled efforts fold away under a count. Archiving hides work and keeps every file; closing a project clears its voice context; only delete removes anything, and it names what would go, offers Archive first and points at the git safety net before you confirm.']}],
 },
 memory:{
  outcome:'Find a belief Ginu is working from, correct it, and see what the dreamer would change.',before:'Have a short conversation about a project or a working preference that matters beyond one reply.',
  example:{prompt:'That is wrong: use pnpm for this project. Remember the correction.',result:'Open Memory and find the note. Its lineage shows the belief this one replaced, so a preference that changed reads as a history rather than as a contradiction.'},
  check:'You can find a remembered fact, tell an assumption from a confirmed detail, and say how to correct or forget it.',
  sections:[{id:'read-memory',title:'Beliefs, not a transcript',body:['Memory holds what Ginu concluded about your work, not what was said. Each note is a belief in a file you can open, and one marked “assumed” is an inference it has never checked with you — the label exists so you can tell a guess from something you told it.','Correcting one is a sentence: what is wrong, and what replaces it. Forgetting a fact and deleting old transcripts are different operations on different data, and the one you want is rarely both.']},
   {id:'dreamer',title:'Run a memory pass with the dreamer',body:['The dreamer looks back through session logs and other work context since its last pass. It looks for repeated conventions, useful decisions and notes that need consolidation. This is how a day’s activity can become durable context for another conversation.','Passes also start by themselves after about 15 minutes of quiet, at most once an hour, and write safe changes without asking. To run one yourself, open Memory, find the dreamer band below the tree, start a pass and read the approval request before confirming: this operation rewrites memory.','After the pass, inspect the changes and review anything sent to Attention. A proposed change that needs your judgment waits for your acceptance. You can still correct a belief or ask Ginu to forget it.']}],
 },
 shell:{
  outcome:'Keep a terminal of your own beside the conversation, and not confuse it with an agent’s.',before:'Make sure tmux 3.0 or newer is available to the process running Ginu.',
  example:{prompt:'Open Shell and run a familiar read-only command, such as pwd.',result:'Your command and its output appear. Nothing types into this terminal but you — the conversation and the agents have their own.'},
  check:'You can find a shell’s directory, switch between sessions, and recognise a running process before closing one.',
  sections:[{id:'shell-sessions',title:'tmux sessions, which is why they survive',body:['Each shell is a tmux session on the Ginu host, so it keeps running when you close the page and is still there after Ginu restarts. That is the point of the surface: a long-running process does not have to live in a window you are afraid to close.','Group related sessions so you can find them again, or order the list by last touched when recency is the better clue. Desktop fits up to three panes at once; a phone shows them one at a time.','Closing a shell names the process running in it and asks first. An exited shell keeps its output, and Restart here opens a replacement in the same directory and group. Without tmux, creating one is disabled with the reason shown, and nothing else in Ginu is affected.']}],
 },
 extensions:{
  outcome:'Create a small reusable skill, try it, then learn where vocabulary, connections and automation fit.',before:'Pick a routine you already know well. Start with instructions that you can verify without a credential or an irreversible action.',
  example:{prompt:'Create a release-review skill. Use it when preparing a release: run the project’s tests, draft a concise note, and ask before publishing.',result:'Open Skills and inspect the saved instruction and its use-when description. Then ask Ginu to use it on a small example and review the actual result.'},
  check:'You have inspected one definition and tried it on a small task. You can explain when it should be used and what still requires your decision.',
  sections:[
   {id:'vocabulary',title:'Start with the words Ginu should know',body:['Vocabulary has its own page under Extensions. Use it for a product name, a person’s name or a term that is repeatedly misheard. The fresh vault’s Ginu entry is a worked example you can follow.','Written is the correct spelling. Spoken is a respelling that helps pronunciation. Hear contains the mistakes the recogniser actually makes. Test your entry in a short phrase, then check the transcript and spoken reply.','The budget strip names entries that do not fit in the current recognition prompt. Raise an important entry’s priority if needed. A common-word alias affects every matching occurrence, so choose one deliberately.']},
   {id:'reusable-work',title:'Give a routine a skill, and a role an agent',body:['A skill is a reusable procedure written down once — how you deploy, how this team writes a design note. It is a native Claude Code skill file: Ginu stores and manages it, the CLI is what loads and runs it. Ask Ginu to create or edit one by conversation, then open its detail page to read the body, source and resources. The use-when line is what decides whether the skill is ever found, so make it specific enough to recognise.','An agent definition describes a role: its instructions, tools and when it should be chosen. Use New agent to create a definition, review the fields and save only when the scope is right. These definitions are separate from Agents, which shows the workers currently running.','Try the definition on one bounded task. If its behaviour misses the intent, refine the instruction and try again before using it across more work.']},
   {id:'connections',title:'Connect a tool or create a useful view',body:['An integration connects an MCP server or a command. Choose the kind first when creating one. Add secret values only in credential slots on the detail view; those values go to the keychain. Do not dictate a secret into the conversation.','Ask Ginu to probe or reconnect the integration, then test a small action. Deleting the definition does not delete its keychain entries.','A surface is a visual renderer for data, such as a project summary. Describe the view you want by voice and refine it in the designer while watching its sample-data preview. The source is read-only; you author the view through conversation.']},
   {id:'automation',title:'Understand existing triggers and workflows',body:['A trigger watches a schedule or event, checks an optional condition and takes its configured action. Open a row to inspect its source, raw definition and history. An error marker explains a failing check; read it before relying on the watch.','A workflow joins steps into a resumable job. Open an existing card to see its canvas. Select a step to edit its fields, add or remove steps, and inspect warnings and run history. Changes to fields save when you leave the field.','Creating workflows, triggers and hooks by voice is not connected yet. Triggers cannot launch workflows, and an already-busy workflow does not queue another run. Build your routine around the capabilities available in the installed build.']},
   {id:'packs',title:'Move and maintain a set of extensions',body:['Use the gear on an Extensions tab to open pack settings. Install a pack from a file, pasted text or a URL. If an item already exists, choose whether to replace it, keep yours or install alongside it.','Export lets you choose items by kind. Credential-shaped values are left out, so plan to configure the destination’s credential slots separately.','Review update notices and differences before replacing your own changes. Automatic updates are off by default. Update checking and schema migration are separate settings: one finds new source content; the other updates the format of your existing items.']},
  ],
 },
 settings:{
  outcome:'Choose the engine and the two audio devices, then prove the choice with one exchange.',before:'Sign in to the CLI you intend to use — beforehand, or from Engine, which opens a sign-in shell for it.',
  example:{prompt:'After changing a device, say: Can you hear me? Keep your reply short.',result:'Read the transcript and listen on the intended output. One short repeatable request is what makes a device change verifiable at all.'},
  check:'Engine reports the CLI you meant to use, and a spoken exchange goes through the input and output you chose.',
  sections:[{id:'settings-check',title:'Two devices, one engine, one change at a time',body:['Engine shows which CLIs are installed and which are signed in, and lets you pick the one this session talks through. Selecting it does not sign you in to that provider — Ginu has no model access of its own, and being signed out is worth ruling out before you go looking for a missing spoken reply.','Input and output are separate choices and should be separate devices. A wireless headset used as both drops macOS into call quality for the whole session, because the microphone never closes; a built-in or wired microphone with headset output avoids it.','Appearance is how the app looks, Connections is who may reach it from another device, and standing permissions decide which actions stop to ask. Three different questions that are easy to conflate when something is refusing to happen.']}],
 },
 'owner-detection':{
  outcome:'Record a voiceprint, see Ginu ignore another voice, and know the two ways back if it ignores you.',before:'Be at the computer itself, in a quiet room, on the microphone you use, sitting where you normally sit.',
  example:{prompt:'After recording, ask someone else to say: Ginu, what time is it?',result:'Nothing is answered and nothing is spoken. Say the same thing yourself and Ginu answers.'},
  check:'Settings lists a voiceprint for the microphone in use, another voice is ignored, and you can turn Owner detection off and back on without losing the voiceprint.',
  sections:[{id:'owner-detection-check',title:'A recorded voice, a switch, and typing as the way back',body:['The voiceprint comes from five phrases you read when asked, each checked before it counts. Nothing you say in ordinary use changes it afterwards; only recording again does, and the old one stays in use until the new one is saved.','The switch is separate from the voiceprint. Off means every voice is answered and the voiceprint stays on disk; only Delete removes it.','Typing is never judged. If Ginu stops recognising you — a cold, a noisy room — type to it, then re-record when you can. A new microphone gets its own voiceprint: choose it, then record. When a voice is refused, a muted line reading “Didn’t recognise the voice” appears in the conversation, with none of the words. That includes another voice breaking in partway through something you were saying. A notice also appears on screen if it keeps refusing a voice; none of this is spoken, so a child talking nearby does not get an answer from it.']}],
 },
 phone:{
  outcome:'Pair a phone, use the same session from it, and end the window deliberately.',before:'Keep your computer awake with Ginu running, and have your own phone to hand.',
  example:{prompt:'How is the audio-test investigation going? What needs me?',result:'The phone shows the same work and the same tasks. Answer a waiting decision only after reading what the action would actually do.'},
  check:'You can open a window, connect, recognise the reconnect state, and say what ends the session.',
  // The search-facing page: its own <title>, H1, lede and description. The
  // rail, the guide index and the app's help keep the short title.
  page:{
   title:'Use Claude Code from your phone, by voice',
   description:'Pair any phone to the Ginu session on your computer and talk to Claude Code or Codex from its browser. Replies are spoken; your computer does the work.',
   intro:'Pair your phone to the Ginu session already running on your computer, then talk to Claude Code or Codex from the phone’s browser. You speak, it answers out loud, and your computer keeps doing the work.',
  },
  sections:[
   {id:'phone-voice',title:'Talking from the phone',app:'omit',why:'site-only',body:[
    'Once the phone connects, its microphone and speaker become the session’s. You talk into the phone, your computer turns the speech into text and passes it to the CLI you chose, and the reply is spoken back through the phone. Cutting in works the same way it does at your desk: start talking and it stops.',
    'The strip above the tabs carries the mic, speaker and pause buttons. Mute the speaker to read replies instead of hearing them, or mute the mic and type. Each running agent gets its own pane on the phone; swipe to step through their terminals.',
    'A short drop in signal reconnects by itself, without a sound. A longer one plays a soft falling tone on the phone, and a rising one when the connection is back.',
   ]},
   {id:'phone-window',title:'A window with a clock on it',body:['You open a connection for a duration: Settings → Connections on your computer, then scan the QR code and enter its passcode. There is no password to remember and no app to install — it is the same interface in a mobile browser, which is why any phone can take it.','The window is protected by being short and by being burnable: five wrong passcode guesses end it on purpose, and it does not come back. An unused code expires, and restarting your computer invalidates the pairing. In all three cases open a fresh window rather than retrying the old code.','A refresh, a tunnel or a locked screen does not end the session — the phone keeps trying for the rest of the window and picks up when the signal returns. Only a phone that stops answering altogether hands the microphone and speaker back to your computer. Stopping Ginu removes the thing the phone was talking to; nothing continues on the phone alone.']},
   {id:'vs-remote-control',title:'How this differs from Remote Control',app:'omit',why:'site-only',body:[
    'Anthropic has its own way to reach a running Claude Code session from a phone, called Remote Control. If you only use Claude Code and want to type to it from the Claude app or claude.ai/code, it is the simpler choice: it is built into Claude Code and needs nothing else installed.',
    'The differences, going by Anthropic’s Remote Control docs: Remote Control works with Claude Code only and needs a paid claude.ai plan, with API keys not supported. Ginu drives Claude Code, Codex or the Gemini CLI with the account each one is already signed in to.',
    'Remote Control routes its traffic through the Anthropic API. Ginu’s phone connection goes directly between your devices where it can; when it can’t, a relay forwards the encrypted traffic without being able to read it.',
    'Ginu’s phone route is built around talking. Speech recognition and the spoken reply both run on your computer, and you can interrupt mid-sentence. What it needs in return: the Ginu app running on your computer, and you signed in to Ginu there before you open a window.',
   ], link:{href:'https://code.claude.com/docs/en/remote-control', label:'Anthropic’s Remote Control docs'}},
  ],
 },
 troubleshooting:{
  outcome:'Narrow a problem to one symptom, one check and a repeatable result.',before:'Keep the exact message or symptom in view. Avoid changing several settings at once.',
  example:{prompt:'Repeat the same short request after each change.',result:'A consistent request helps you tell whether a different microphone, resumed conversation or answered permission actually resolved the problem.'},
  check:'You can describe what happened, the setting you checked and the result of the same request afterward.',
  sections:[{id:'asking-for-help',title:'Give support a useful starting point',body:['Include the symptom, what you expected and the steps you already tried. If it concerns one task, say whether it is queued, running, blocked or finished.',{md:'Read transcripts and logs before sharing them: they may contain your words and project details. The contact page gives you both a form and the current email address.', app:'omit', why:'site-only'}]}],
 },
 reference:{
  outcome:'Find a command or file location and understand its scope before using it.',before:'Use the command menu for current actions, and keep a copy of any data you intend to preserve.',
  example:{prompt:'/permissions',result:'Inspect the standing permission grants before deciding whether any should change. Removing conversation data is a different operation.'},
  check:'Before you delete anything, you know what it holds and whether you need to keep a copy first.',
  sections:[{id:'reference-scope',title:'Use the reference as a lookup',body:['The lists below are organised by command, keyboard action and stored data. Start with the thing you want to do, then check the argument and scope rather than running a command just because it is nearby.','Clearing conversation data does not revoke standing permissions. Raw audio is not normally saved. The files on disk are not encrypted by Ginu; disk encryption is a separate control.']}],
 },
}

// What each screen shows, in more detail than its ⓘ panel has room for.
// The panels keep to 60 words (docs/info-panel-copy.md); the rest of what
// was true in them lives here, so the guide, `taskctl help` and Ask Ginu
// can still answer it. One section per panel, id `panel-<surface key>`.
const screenDetail = {
 "work": [
  {
   "id": "panel-work-projects",
   "title": "The Projects page",
   "body": [
    "- One card per project: title, one-line description, status and task progress, twelve to a page. The filters live in the address, so a reload keeps them.",
    "- **Finished** holds complete and cancelled projects; **Archived** is a separate filter, and **All** shows everything."
   ]
  },
  {
   "id": "panel-work-products",
   "title": "The Products page",
   "body": [
    "- A product holds its repositories, resources and guidelines. Projects point at a product; the product never lists them, so open it and use **See related projects** to see its efforts."
   ]
  },
  {
   "id": "panel-work-product",
   "title": "A product page",
   "body": [
    "- **Repositories & resources** groups repositories, packages, docs and more by kind. A repository is recorded by its remote address, and Ginu matches the local clone on this machine.",
    "- **How to work on it** holds build instructions, guidelines and connected tools.",
    "- **Decisions & conventions** lists what Ginu has recorded for this product; expand one to read it.",
    "- The **…** menu offers note editing, archive and delete."
   ]
  },
  {
   "id": "panel-work-project",
   "title": "A project page",
   "body": [
    "- The top shows the next step and any workers on the project. **Make active for voice** sets the spoken context.",
    "- The **Brief** has its own **Edit**, which changes it in place.",
    "- Stage files (research, requirements, design, tasks) are optional, and only the ones that exist are listed. Open one to read, **Edit** or **Accept** it; accepting a tasks file puts its tasks on the board.",
    "- Each task has **Run** and **Delete**. **Run next** hands the first queued task to Ginu, who checks the order before starting it.",
    "- The **…** menu holds editing, changing the product, **Mark complete**, **Cancel project**, archive and delete. Only delete removes files."
   ]
  },
  {
   "id": "panel-work-stage",
   "title": "A stage file",
   "body": [
    "- A stage file is one of a project's research, requirements, design or tasks documents. Saving and accepting each make a single vault commit, which you can revert from the file's history."
   ]
  }
 ],
 "agents": [
  {
   "id": "panel-agents",
   "title": "The Agents screen",
   "body": [
    "- Every agent works in its own isolated copy of the code. Its card shows the real terminal, not a summary written afterwards.",
    "- The top line names the engine, model and role running it, with a run timer that stops at the final time once it ends.",
    "- Type into a card's input box to redirect the agent mid-run. Your message shows in its terminal at once, marked **sent to** its role. If it can't be delivered it stays above the box with the reason, and **Retry** or **Edit**.",
    "- **Live** shows only agents running now. A run moves to **Archive** 72 hours after it finishes. The archive keeps the last 20 runs per label, 100 per agent and 500 overall, dropping the oldest first.",
    "- Opening an archived run shows its handover: the summary and result it reported, each capped at 400 characters. It is not a full transcript.",
    "- Choose how many terminals show at once. Drag the seam between two cards to grow one, or double-click it to make them level again.",
    "- A terminal opens with its recent history; **Load earlier lines** brings more. On a phone each running agent gets its own pane: swipe, or tap the dots."
   ]
  }
 ],
 "tasks": [
  {
   "id": "panel-tasks",
   "title": "The Tasks board",
   "body": [
    "- ▶ on a **Next up** card asks before it starts anything. **Running** mirrors live work.",
    "- **Mark all seen** clears the dots on **Done**. Older work is in **History**.",
    "- A finished card says **Awaiting review**, **Merged to release** or **Merged to main**. Failures and cancellations stay flagged.",
    "- **paused: usage limit, resumes ~2:30** means the task is waiting out its engine's limit and will pick up on its own, same conversation and branch.",
    "- **resumable until 14:30** on a finished card: a follow-up sent before then reopens the same agent, worktree and branch. It reads **Resumed** while it works.",
    "- Open an **Orphaned** task to **Resume from its branch**, or cancel it. Branches stay untouched.",
    "- **Ginu is checking…** on a running card means Ginu is deciding a permission for it. A task's details link to the decisions Ginu made for it.",
    "- A small tag such as **Personal** or **Work** is Ginu's guess at what a task is about. It is a label only; change it in the task's details and your choice is kept. The **category** filter narrows every lane.",
    "- Over the relay, each lane loads a screenful at a time; scroll to the end or tap **load more**.",
    "- **New task** files a task or a reminder. VS Code chats sit in their own group above the lanes."
   ]
  },
  {
   "id": "panel-backlog",
   "title": "The Backlog tab",
   "body": [
    "- Pick a folder on the left, then an item: it opens in a card beside the list (full screen on a phone), with a close button back to the list. Nothing is open until you choose one.",
    "- A project folder follows its task list's order. **Run next** asks Ginu to start the first ready one. Loose items under **No project** can be dragged into order.",
    "- You can edit an item while it is queued; comments go to the agent when it runs.",
    "- ▶ asks before it starts anything; reminders show ☐ instead. **Delete** removes an item and **Undo** brings it back.",
    "- The toolbar is a search box, **Filter** and **Run next**. **Filter** holds project, type, **category** and **Order**. They apply to every folder, and reordering waits until they are cleared.",
    "- **Order** is remembered in this browser. Dragging needs **Folder order**.",
    "- Each row shows the title and one muted line: when it was created (hover for the exact date), who it is for, due date, priority and comments."
   ]
  },
  {
   "id": "panel-tasks-history",
   "title": "The History tab",
   "body": [
    "- **Status** reads **Awaiting review**, **Merged to release**, **Merged to main**, **No changes**, failed or cancelled.",
    "- The footer sets rows per page and moves between pages."
   ]
  }
 ],
 "shell": [
  {
   "id": "panel-shell",
   "title": "The Shell screen",
   "body": [
    "- Every running shell gets a pane. The number you pick is the **columns**, up to 4 and never more than your shells; the rest wrap into rows, so 5 shells at 3 columns is 3 over 2. With no shell running, **+** is the only thing on screen.",
    "- Click a row in the list to show it in the focused pane. A dot means busy, a ring idle, a wedge **needs attention**, a square or cross stopped.",
    "- **⋯** on a row or pane renames it, moves it to a group, brings a closed pane back, restarts it, or ends it with **End shell**, which asks only if something is running.",
    "- With several panes, the expand icon (or **Ctrl/Cmd+Shift+Enter**, rebindable in Settings) fills the area with one shell; press it again to get the same panes back.",
    "- A stopped pane keeps its output: **Restart** or Enter brings it back in place. Stopped shells clear after ten minutes off screen. If a shell ends, the grid refills around it.",
    "- The header's **⋯** holds **New group** and sort; a group's **⋯** renames or removes it. Shells lost in a restart get one line: **Reopen** or **Dismiss**.",
    "- On Windows and Linux, **Ctrl+C** copies a selection and otherwise interrupts, **Ctrl+V** pastes, and **Ctrl+Shift+C/V** always copy and paste.",
    "- On a phone the list comes first: tap a row for its pane and swipe between the ones you opened. Tap the terminal for the keyboard; a strip above it adds **Esc**, **Tab**, **Ctrl** (tap, then a letter) and the arrows. Swipe to scroll.",
    "- If tmux is missing, the screen explains what to install."
   ]
  }
 ],
 "scratchpad": [
  {
   "id": "panel-scratchpad",
   "title": "What the scratchpad shows",
   "body": [
    "- **Copy** gives the raw source. A fenced code block inside markdown has its own copy button for just that block. **Raw** shows the source so you can point at a line; selecting text never switches the view for you.",
    "- A code review offers **Accept**, **Abandon** or **Not now**. Not now parks it as a chip above the pad: the chip reopens it, its **×** removes it, and one nobody returns to clears after a day.",
    "- A mermaid diagram renders as a picture. Open it full screen from the diagram, its expand chip or the header's **diagram** button: scroll to zoom, drag to pan, double-click to reset, **Esc** to leave. A narrow window shows the source instead.",
    "- Images show alone, in a grid or as a before and after. Full screen, scroll or pinch to zoom, drag to pan, and step through with the arrows or a swipe.",
    "- An agent's panel is the same one as on the Agents screen: its terminal and input box.",
    "- A **page** is a briefing a team member built for you, with numbered sections. An explainer page shows one step at a time; **Back** and **Next** step it yourself. Select inside a section and ask \"what is this?\" and Ginu knows which part you mean. Pages are kept 30 days. A recorded page plays as a video with chapters, captions (**C**) and full screen (**F**).",
    "- A wide table scrolls sideways in its own box. A pushed choice lists its options; tap one to answer, exactly as if you had typed it.",
    "- Opening remote access shows the pairing QR and passcode here until the phone connects or it times out.",
    "- **Expand** fills the window and stays while new things arrive. **Sun** switches the pad to the Light base, **−** and **+** resize its text. Closing the pad sticks across a reload until the next push."
   ]
  }
 ],
 "commands": [
  {
   "id": "panel-commands",
   "title": "The command menu",
   "body": [
    "- The list comes from Ginu itself, so a command it gains appears here with no update to the app. It filters as you type.",
    "- **Tab** completes a command's name and lands you on its argument.",
    "- A dot marks the heavier commands, such as `/swap` or `/remote`. You can run any of them yourself from here; the dot means Ginu has to check with you before running one on its own."
   ]
  }
 ],
 "memory": [
  {
   "id": "panel-memory",
   "title": "The Memory screen",
   "body": [
    "- **Notes** opens on **Recently confirmed**. Pick a topic for a list grouped by the day each note was last confirmed; click a note to read it beside the list, with its history at the foot. **×** closes it; on a phone it fills the screen with a back control.",
    "- **Forget note** removes the note and its search entry, after you confirm.",
    "- An **As of** note is a snapshot of work in progress, retired once that work ships.",
    "- **Sessions** groups finished conversations by day. Pick one and the list narrows to a third while its handover and transcript open beside it, scrolling on their own; pick another to swap, **×** to close. Every Memory list pages 20 at a time: use the arrows under the list, which reads Page N of M; the page you leave is not kept in memory.",
    "- **Dreamer** lists passes by day; a pass opens beside the list the same way. Its side panel shows the automatic triggers and when they last checked, and the control above the tabs names the current phase.",
    "- For exact words across Ginu, use the top bar's search."
   ]
  }
 ],
 "reference": [
  {
   "id": "panel-shortcuts",
   "title": "Keyboard shortcuts",
   "body": [
    "- Groups: **Everywhere**, **App**, **Conversation**, **Machine feed**, **Terminal** and **Video player**.",
    "- A changed shortcut takes effect at once and is kept for this kind of computer.",
    "- Ginu refuses a key your system reserves, one already used in the same place, or one the shell needs, and says which.",
    "- **Fixed** shortcuts and the **Everywhere** mute key can't be changed yet.",
    "- Mute, Open Settings, Restart and Quit belong to the desktop app's menu, so a browser tab doesn't list them. Mute works with another app in front."
   ]
  },
  {
   "id": "panel-settings-data",
   "title": "Settings: Data",
   "body": [
    "- The agreement row shows the version you accepted and when. It is kept on this machine; signed in, your account gets a copy too.",
    "- **Import context…** reopens the first-run import screen, filled in with the folders you named before, and lists every import this machine has run, each with a revert."
   ]
  },
  {
   "id": "panel-help",
   "title": "The Help page",
   "body": [
    "- These are the website guide's articles, minus what only makes sense on the site. An article stays in the filtered list when it contains every word you typed.",
    "- **Ask Ginu** takes you Home for the answer.",
    "- Above the list: **Take the tour**, **Keyboard shortcuts**, **Report a bug** and **What's new**. A phone leaves out shortcuts, shows the list first, and the crumb takes you back to it.",
    "- The desktop app's **Help** menu carries the same items."
   ]
  }
 ],
 "settings": [
  {
   "id": "panel-permissions",
   "title": "Settings: Permissions",
   "body": [
    "- In **Full auto** Ginu does the work and only checks with you about pushes, publishing, sudo and deletes. Switching to it asks you to confirm once per session.",
    "- **Edit automatically** lets edits, commits and commands inside the project run. **Ask** puts every change to you. **Read only** looks and answers and changes nothing.",
    "- Switching is instant, and workers follow your mode, never wider.",
    "- **Always asks** lists what reaches you in every mode, history rewrites and system changes included. These can't be made automatic.",
    "- **Activity** shows recent decisions, including the ones Ginu made for a worker; tap a row for the reason. **Never ask for…** holds your standing exceptions, and you can revoke any of them here."
   ]
  },
  {
   "id": "panel-profile",
   "title": "Settings: Profile",
   "body": [
    "- **Details** are one row each. Point at a row, or tab to it, for **Edit** and **Delete**; the small tag after a value says whether Ginu learned it or you told it.",
    "- Ginu works fully signed out. To sign in, choose **Continue with Google**, **Apple**, **GitHub** or **email**; email sends you a code. Each linked sign-in has **Sign out**, and one with no address offers to add a verified email. **Delete account** confirms first, then queues the deletion. The iPhone app has no sign-in section.",
    "- Your avatar is your provider's picture, one of five animal presets, or a photo kept only on this device. The avatar in the corner of the side navigation opens this page.",
    "- **Usage** charts the last 30 local days. **Sessions** shows ten at a time with **Newer** and **Older**; the count above is the true total. Incognito sessions are not counted.",
    "- **Ask me by voice**: **On**, **Not now** (it asks again later) or **Never**. Ginu asks one question at a time, when the room is quiet.",
    "- **Reset the installation identifier** confirms first. The usage-reports switch is in Settings › Data."
   ]
  },
  {
   "id": "panel-voice",
   "title": "Settings: Voice",
   "body": [
    "- **Speaking**: choosing a voice plays a sample.",
    "- **Listening**: **Patience** sets how long Ginu waits; **Learned adjustment** is nudged separately. **Owner detection** keeps one voiceprint per microphone. **How sure before answering** sets the match score a voice needs, and coloured marks show where your recent voice landed: green answered, red refused. The automatic line is set when you record and is never adjusted as you talk.",
    "- **Devices**: each microphone shows whether it has a voice fingerprint, with **Record** or **Re-record**. **Check for echo** plays a short sound and listens for it, and can be run again. A new Bluetooth or USB device may chime once. On a phone these are your computer's devices.",
    "- Changes wait for Ginu to confirm them, and a failure says why."
   ]
  },
  {
   "id": "panel-appearance",
   "title": "Settings: Appearance",
   "body": [
    "- The theme is shared by every screen on this computer; the other choices stay on this device.",
    "- Accents: **Iris**, **Sky**, **Teal**, **Ember**, **Rose** and **Graphite**. The accent colours selection, links, focus and your side of the conversation; state colours never change.",
    "- **Text size** moves in 1% steps, and the sample beside the slider resizes as you drag.",
    "- **Living mark** is the view of running tasks on Home: **Orbital** spreads them out, **Rack** is compact. They are the same tasks either way.",
    "- **Editor** turns a file named in an edit line into a link that opens it at that line in VS Code, Insiders or Cursor. **None**, the default, leaves plain text; phones never show the link.",
    "- **Show labels** is on by default. With it off, hover or focus an icon to see its name. The phone's bottom bar always keeps its labels.",
    "- **Fonts** are built in, each shown with a sample. **Motion** follows your device's reduced motion setting; **Always reduce** overrides it.",
    "- Arrow keys move between choices within a group."
   ]
  },
  {
   "id": "panel-engine",
   "title": "Settings: Engine",
   "body": [
    "- Four tabs: **CLI**, **Workers**, **Rules** and **Diagnostics**.",
    "- **CLI**: changed mid-conversation, the conversation moves over at the next pause, carried by a written handover, with a notice until it lands. **Refresh status** checks CLI access; **Sign in** opens the CLI's login in a shell, then refresh again.",
    "- **Models**, on the CLI tab: the conversation and each tier get a list of every model the CLI offers. **unpin** or **recommended** hands a choice back to Ginu. **Refresh** re-reads the list and never moves a pin; if a pinned model disappears, that row runs the recommendation and says so. **Set a model per agent** opens a tier's agents. **apex** is an escalation for one spawn.",
    "- **Workers**: the at-once limit, and **Worker engine**, which follows the CLI above unless you send individual tiers elsewhere. Model overrides show here read-only.",
    "- **Rules** are per engine: **starter**, **learned** (you corrected the same thing twice) or **yours**. Ginu never changes yours. Rules can't touch permissions or consent, and apply from the next new conversation.",
    "- **Diagnostics**: **Engine on this machine** lists each local part with **What runs it**, **Where it runs**, **Speed vs budget** and **Health** (healthy, not healthy, or not checked). **re-measure** takes a fresh pass. **Audio** shows whether echo cancellation was verified this launch. **Show log** opens the last 200 lines of the session log; restarting the session is desktop only."
   ]
  },
  {
   "id": "panel-updates",
   "title": "Settings: Updates",
   "body": [
    "- The verdict beside **Check now** reads up to date, an update is ready, the check failed, or nothing is published for this platform. Daily background checks stay silent.",
    "- Separately, about every half hour Ginu looks for service notices, which show in the bell.",
    "- With automatic install on, updates download in the background and install at the next restart. It is off by default.",
    "- If an install fails, the next launch shows **failed** here with the reason, and the log keeps it too.",
    "- **running** is the app's own version. A session started from a terminal can report an older one, on its own line.",
    "- **See what's new** tours what changed since you last looked, newest first, up to eight stops.",
    "- Updates never touch your vault, memory or recordings."
   ]
  },
  {
   "id": "panel-settings",
   "title": "Settings on a phone",
   "body": [
    "- Each row opens its page. The machine row, Help, feedback and your profile are on the **More** tab instead.",
    "- On a computer, Settings opens straight onto Appearance, with every group in the side navigation."
   ]
  },
  {
   "id": "panel-connections",
   "title": "Settings: Connections",
   "body": [
    "- Signed out, the panel offers **Continue with Google**, **Apple**, **GitHub** or **email**. If sign-in isn't available, the controls stay and an open pairing window still shows.",
    "- Pick a preset or set hours and minutes directly. Any refusal, including being signed out, is shown here.",
    "- **Close pairing window** cancels it. Codes disappear after the phone connects or the window expires.",
    "- A connected phone shows the time left. **Observed on this page** is when this page saw it, not when the connection started. **Extend** tops up on the relay, capped per session.",
    "- Saved machines are managed on a computer only, and kept on that device. They are added by address and switched explicitly; one that is missing or ambiguous is refused, never guessed."
   ]
  },
  {
   "id": "panel-machine",
   "title": "The machine row",
   "body": [
    "- Each saved machine shows its address. If one can't be resolved, Ginu refuses rather than connecting somewhere else. **Stay on this machine**, on the unreachable screen, returns to the default.",
    "- **resync** also clears crashed sections, and leaves an attached shell or phone call alone. On a remote client the top bar's **resync** icon does the same."
   ]
  }
 ],
 "troubleshooting": [
  {
   "id": "panel-feedback",
   "title": "Reporting a bug",
   "body": [
    "- The rail's bug icon opens straight into a bug report; the **?** menu in the top bar offers all three kinds.",
    "- Before a log is attached, Ginu scrubs paths, your username, machine name and anything that looks like a key, then shows the exact text. Nothing sends until you confirm.",
    "- Signed in, Ginu emails you about the report. Signed out, the optional email is used only for that report.",
    "- A failed send stays queued and retries. Keep the reference; **Send another** starts a fresh form, and reopening always starts blank."
   ]
  }
 ],
 "conversation": [
  {
   "id": "panel-home",
   "title": "On the Home screen",
   "body": [
    "- Dictation appears in the message box as you speak. **Attach** sits beside it and the send button is always there. The box grows upward as you write, up to about 40% of the window, then scrolls. On a phone, Enter adds a line and **send** sends.",
    "- The conversation follows the latest line unless you've scrolled up; **latest** brings you back. A sent line shows at once, marked **sending**, and returns to the box with the reason if it didn't go through.",
    "- Before a session starts, Home is the landing: a greeting, a place to type, and **Start conversation** to speak. It shows how much Ginu still needs to download the first time. If the engine's CLI is signed out, Start conversation offers **Sign in** instead of opening the mic.",
    "- **Picked up where we left off** means Ginu resumed the last conversation, within six hours and in the same folder. After that, or after **New** (or saying \"start fresh\"), it starts blank; nothing is deleted. **show earlier** reaches further back within the current one.",
    "- Muting the speaker is the only way into text mode: replies show here instead of being spoken. If the speaker stops working, Ginu says so once and switches to text by itself.",
    "- Incognito shows a banner under the streams list: Ginu saves nothing from here, but your model provider or organisation may still log requests.",
    "- **Pause** means nothing is heard, said or shown, while Ginu keeps starting and merging tasks silently. Resuming adds one line marking the pause, then a short spoken summary.",
    "- A permission card above the transcript has **Approve**, **Deny** and a small **×** that hides it without answering; **dismissed · bring back** returns it. The mic, speaker and pause buttons change at once, with a spinner until Ginu confirms; if it refuses, or says nothing for 5 seconds, they flip back.",
    "- The sliders icon beside the mute buttons picks the microphone and speaker, with a live mic level. A dot on it means a chosen device wasn't available and Ginu fell back.",
    "- **Streams** lists the work you own now. Closing one drops it off without deleting anything; parked streams sit behind one **N parked** line.",
    "- When Ginu keeps something you said, a **✎ remembered** line names the note at that moment, so you can judge it while you remember saying it. Prune them in **Memory**.",
    "- Notices appear on screen only, never spoken: **Ginu is ignoring this voice**, **No voiceprint for this mic yet**, and **Voices on the phone aren't being checked yet**. **Echo cancellation doesn't seem to be working** is also spoken, after Ginu hears itself three times; **Re-check** re-measures.",
    "- **Find**, the search icon on the conversation or the machine feed (`⌘F` or `Ctrl+F`), highlights matches in that panel only. **Enter** and **Shift+Enter** step through them.",
    "- **The tour** walks the main screens; say \"show me around\" or use **Take the tour** at the foot of any ⓘ panel. **Ask Ginu**, in an ⓘ panel's title, asks about that screen here.",
    "- The **machine feed** below is Ginu's ops log. The corner tile shows **cpu**, **mem** and, on a Mac, **gpu**; a missing gpu row means it can't be read, never zero."
   ]
  },
  {
   "id": "panel-search",
   "title": "Search",
   "body": [
    "- Groups: conversation, machine feed, projects (with their stage files), tasks and memory notes. Nothing leaves this machine.",
    "- It matches the words you type, in any order, ignoring case. What's on screen comes first; older conversations from the last 30 days, files and memory follow.",
    "- Open it with the search icon in the top bar, or its shortcut (`⌘K` or `Ctrl+K` by default). **Esc** closes it."
   ]
  },
  {
   "id": "panel-vscode-chat",
   "title": "Chat in VS Code",
   "body": [
    "- Tabs: **+** opens one, double-click renames, **×** closes.",
    "- **Ginu: Open Chat** (`Ctrl+Alt+G`, or `Alt+Cmd+G` on a Mac) opens the chat in the right-hand side bar; older editors keep it on the left.",
    "- Replies render as markdown. Paths in replies link to that line; other web links open in your browser. The editor's ask-about-this command adds your selection as a chip.",
    "- Lanes you start show on a **Team** line. Files Ginu edits stay its own for 10 minutes. Closing the window closes its chats.",
    "- By voice, say \"tell VS Code…\" or \"tell the parser chat…\" to reach a chat by name. When this window is focused, code questions come here after any turn in progress. You hear one sentence back and the answer stays here; \"no, that was for Ginu\" moves the last one back."
   ]
  }
 ],
 "phone": [
  {
   "id": "panel-remote",
   "title": "The remote chip",
   "body": [
    "- The chip is dark whenever no phone is attached, even with remote access switched on. Its tooltip names the phone's mode, display or audio only, and the time left.",
    "- The session lasts as long as the window you opened. A refresh, a tunnel or a locked screen doesn't end it: the phone keeps trying and picks up again when the signal is back. Silence doesn't end it either.",
    "- After a real drop, the mic and speaker stay with the phone while the session is open, and the conversation says so. Typing on the computer, or disconnecting, brings them back.",
    "- On the phone, a real drop plays a soft falling tone and its return a rising one, at most a pair a minute. Ginu never mutes you on its own; if it thinks you've gone, it asks aloud whether to mute. If something else has muted the mic and you keep talking, a soft double tap says it can't hear you.",
    "- It ends when you disconnect from the phone, from **Settings › Connections** (which asks you to type `confirm`), or with `/remote off`. If the relay loses the session for good, it ends and the conversation says so.",
    "- Five wrong passcode guesses burn the window: the chip says so, and the phone must scan a fresh code. A restart of the computer also needs a fresh code."
   ]
  },
  {
   "id": "panel-more-tab",
   "title": "The More tab",
   "body": [
    "- The line under your name says whether you're signed in. The iPhone app shows name and avatar only.",
    "- **Remote session** appears only when this phone is connected to a computer. **Disconnect** asks first.",
    "- **Help**, **Send feedback** and **Report a bug** follow. **Settings** carries an update tag when one is waiting."
   ]
  },
  {
   "id": "panel-live",
   "title": "The Live tab",
   "body": [
    "- On **Tasks**, a coloured left edge means at least one needs you, and those are listed first. Below them: running, next up, and done in the last day.",
    "- The tab's badge counts only what is stopped until you act: a permission ask or a task blocked on a question. It disappears at zero. Finished work waits in the bell.",
    "- A card shows bars instead of a number until its data has arrived."
   ]
  },
  {
   "id": "panel-library",
   "title": "The Library tab",
   "body": [
    "- **Work** shows the project that is active for voice, its stage and how many of its tasks are done, then how many products and active projects you have.",
    "- **Memory** shows how many notes there are, when memory was last updated, and whether the dreamer is idle, running or failed. How many were added this week, and the two newest notes, arrive once fetched; if they can't be, the card stays as it is."
   ]
  }
 ],
 "extensions": [
  {
   "id": "panel-extensions",
   "title": "The Extensions overview",
   "body": [
    "- Skills, agents, integrations and surfaces can be created by talking to Ginu. Workflows, triggers and hooks can't yet.",
    "- If the character count is capped, some installed items are no longer named to the model, and a note says so.",
    "- Installing a pack asks about anything that collides with what you have.",
    "- The gear opens **Extensions settings**: packs, updates, schema and modified items."
   ]
  },
  {
   "id": "panel-extensions-settings",
   "title": "Extensions settings",
   "body": [
    "- Reached from the gear on any Extensions tab, not the overview.",
    "- A pack collision asks whether to replace, keep yours, or install alongside. **export pack** picks per kind and leaves out anything credential-shaped. Every installed pack is listed, read from its receipt.",
    "- The check interval (never, hourly, daily or weekly) edits the update-check watch itself; never pauses it without deleting it. **Check now** runs one pass; the last and next checks show as times.",
    "- Migration changes an item's format, not what it does. A non-zero count carries one action to apply them all.",
    "- **Modified items** is absent when nothing has been edited."
   ]
  },
  {
   "id": "panel-extensions-vocabulary",
   "title": "Vocabulary",
   "body": [
    "- A vocabulary entry biases the transcriber toward a word it mishears and gives the voice a respelling for saying it.",
    "- Every fresh vault ships with one worked example, **Ginu** itself, explained above the list.",
    "- The transcriber's prompt has a hard character cap, so a low-**priority** entry can fall out. It is named, not hidden, with **raise its priority to include it**.",
    "- A common English word as an alias is flagged but allowed. Every hearing of that word is then corrected, not only when it means your entry."
   ]
  },
  {
   "id": "panel-extensions-workflow-runs",
   "title": "Workflow runs",
   "body": [
    "- The list gives each run's state, start time, length and who started it. Starts that ended before finishing a step fold into one line you can open.",
    "- A run's steps show when each began, how long it took and its verdict, with **open task ↗** where it started one. A failed step shows its whole error.",
    "- The graph paints each step by how it ended; click one, switch back, and it stays found. Side-by-side steps sit in a column each, with one row after them saying how many passed.",
    "- **Run** starts the workflow now."
   ]
  },
  {
   "id": "panel-extensions-agents",
   "title": "Agent definitions",
   "body": [
    "- An agent definition's body is added to a worker's prompt when one spawns with it. It is separate from the Agents screen, which shows the workers actually running.",
    "- Built-ins are locked to their tier, mandate and tools. Read-only roles stay read-only; the rest follow your mode. `code` and `tests` mandates are prompt text only.",
    "- The slot chip names the role a pair lands on, or a dash when it has none; that is correct, not an error.",
    "- **+ new agent** asks for a name, an accepted use-when, tier, mandate, ceiling, products, tools, integrations, skills and a body. Nothing saves until **create**.",
    "- A model override applies only while Ginu runs on that engine, or everywhere once you confirm **Always use this engine**. If the model disappears, the agent runs its tier and you're told.",
    "- **delete** checks first for triggers and workflow steps that name the agent. **edit ›** opens the review panel, and **accept** commits the change."
   ]
  },
  {
   "id": "panel-extensions-integrations",
   "title": "Integrations",
   "body": [
    "- A command integration carries a check and a fix. Open a row for its detail: edit, pause or delete.",
    "- The form has no value field, and Ginu refuses a secret said aloud.",
    "- Everything here can also be said, such as \"add an integration for my dev account\". Probing and reconnecting aren't on this screen; ask Ginu for those."
   ]
  },
  {
   "id": "panel-extensions-skills",
   "title": "Skills",
   "body": [
    "- A skill is a native Claude Code skill file. Ginu manages it, but the CLI is what loads and runs it.",
    "- A badge also marks a skill found in a repository but not yet adopted.",
    "- Sort order: the active project's skills, then skills with no product, then the rest.",
    "- Open a skill to read its body, its source and its resource files. Installing and exporting are also done by asking Ginu."
   ]
  },
  {
   "id": "panel-extensions-surfaces",
   "title": "Surfaces",
   "body": [
    "- A surface is an HTML and CSS template shown in a sandboxed frame. Nothing in it can run as script; where it can't express something, Ginu falls back to markdown.",
    "- The preview uses the surface's own sample data. The phone glyph means the sample doesn't fit a phone screen; the triangle carries the first thing worth fixing."
   ]
  },
  {
   "id": "panel-extensions-triggers",
   "title": "Triggers",
   "body": [
    "- A one-off time fires once and then reads `done`, or `missed` if Ginu was off past its grace period.",
    "- The optional check is always cheap and deterministic: a script or an integration's last verdict, never a model's judgement. Judgement belongs in the action.",
    "- A filed task is started only with `act_now`, and saved only with a project that links a repository.",
    "- Chains stop after three hops (trigger, task, trigger…), marked `suppressed`. A failing check's back-off is named in its tooltip.",
    "- The new-trigger form asks for a name, **when** and **do**, and creates it off unless you tick **Turn on now**. Click a row to edit, pause or delete. **view raw** shows the YAML; **audit** runs a read-only pass over every area.",
    "- A hook is a trigger pointed inward: Ginu waits for `allow`, `block` or a change, then times out to allow. Filter to **hooks** for their history."
   ]
  },
  {
   "id": "panel-extensions-workflows",
   "title": "Workflows",
   "body": [
    "- Steps can be an agent, a skill, a branch, a loop or a checkpoint. The strip above the cards never counts a waiting or queued run as work.",
    "- On the canvas, branches are columns and a loop is a frame around its body. The vertical or horizontal switch is remembered on this device; phones stay top to bottom.",
    "- A selected step says what it does, what comes next, what happens if it fails, and its last result. **Edit this step** unfolds its fields; **Enter** or leaving saves, **Esc** cancels. The **{}** button offers what's in scope. With nothing selected, the side panel reads the workflow back as a numbered outline.",
    "- **Pause** holds after this step, or now, which stops the step and reruns it on **Resume**. A status strip shows the run's state, the step in flight and the last result, with **Open run**.",
    "- An agent or skill step needs a project with a repository, or saving refuses. A workflow set to queue holds a new start until the run ahead finishes.",
    "- **Review** opens a proposed workflow read-only; **Accept** adds it switched off, and **Reject** can send a reason back."
   ]
  }
 ],
 "quickstart": [
  {
   "id": "panel-onboarding-gate",
   "title": "First run: the agreement",
   "body": [
    "- The privacy notice's activity-by-activity detail is behind its own disclosure, closed to start.",
    "- Usage reports send a random install id, session times, app version and OS family, never linked to an account. **What this sends** expands the detail. You can change it later in Settings › Data.",
    "- The checkbox names the exact agreement version. If the terms change later, this screen comes back with a note, and your reporting choice is kept."
   ]
  },
  {
   "id": "panel-onboarding-prereqs",
   "title": "First run: prerequisites",
   "body": [
    "- Each CLI card reads its own state: not installed (**Install**, where automatic), installed but signed out (**Sign in**), or ready. The row passes once any one card is ready.",
    "- A missing row shows its install command with **copy**. git's **Install** is Windows only; a CLI's own install runs on Mac, Windows and Linux, into your home folder on Linux. If an install fails, the reason says what to run by hand.",
    "- A row that doesn't apply on this platform sits in its own quieter group and never counts as missing.",
    "- **Continue** stays disabled until git and one CLI are ready, and names what's left. The bottom line says how much Ginu will download the first time."
   ]
  },
  {
   "id": "panel-onboarding-engine",
   "title": "First run: choosing the engine",
   "body": [
    "- A detected CLI that Ginu can't drive says so rather than appearing as a choice.",
    "- **Re-check** probes every CLI's install and sign-in state again.",
    "- With nothing installed yet, Ginu still starts in text mode, and detection tries again on every launch."
   ]
  },
  {
   "id": "panel-onboarding-import",
   "title": "Importing from another CLI",
   "body": [
    "- Ginu always looks for user-level instructions; named project folders add their local ones.",
    "- The scan groups what it finds by CLI and scope, with a checkbox and a count. Something secret-shaped or too large is blocked, and anything already imported starts unchecked.",
    "- **Import nothing** is a real choice. First run no longer shows this screen; open it from Settings › Data › **Import context…**.",
    "- Only a small, named list of instruction and memory files is ever read."
   ]
  },
  {
   "id": "panel-onboarding-finish",
   "title": "First run: finishing",
   "body": [
    "- With the voice option, Ginu asks for your name and a few basics at a quiet moment once you are talking. Either choice takes you straight to Home."
   ]
  }
 ],
 "attention": [
  {
   "id": "panel-attention",
   "title": "The Attention panel",
   "body": [
    "- A task finishing or failing isn't an action for you, so it doesn't appear here.",
    "- Cards are ranked: what a task is stopped on first, then due items, then reviews. Cards for one goal share a heading. **Acknowledge** clears a heads-up.",
    "- Some cards close themselves once the action is evidently done; the closed list says how Ginu knew.",
    "- An ask from VS Code shows **waiting in VS Code**.",
    "- The panel never closes itself. On a phone the bell opens it as a page."
   ]
  }
 ]
}
for (const [slug, sections] of Object.entries(screenDetail)) lessons[slug].sections.push(...sections)
