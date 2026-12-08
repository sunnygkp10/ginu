"""The shell half of the four verbs.

This is what the MAIN SESSION runs, via its ordinary shell tool, to drive
workers — the smallest surface every agent CLI already has
(docs/decisions/0013). It speaks one JSON line to the session's unix socket
and prints the reply.

    python -m vori.taskctl spawn --title "<name>" [--role <role>] [--model <tier>] [--engine <platform>] [--stream <s>] [--project <p> [--task <line-id>]] [--store repo|desk] [--repo <path>] [--product <p>] [--narrate] <label> <prompt...>
    python -m vori.taskctl queue --title "<name>" [--role <role>|--executor me] [--priority low|normal|high] [--engine <platform>] [--source <s>] [--due <date>] [--project <p> [--task <line-id>]] [--store repo|desk] [--repo <path>] [--product <p>] <label> [prompt...]
                                                  # --priority high spawns an agent task on filing
                                                  # --project (spawn and queue both) binds the card to a line of
                                                  # that project's tasks.md: the title must name an open line, or
                                                  # pass --task <line-id>. No --project files a loose task, which
                                                  # is a normal thing to do.
                                                  # --store/--repo/--product (spawn and queue both) say where the
                                                  # lane runs: --repo <path> cuts from that repo, --store desk puts
                                                  # it on vori's desk, --product binds a product with no project.
                                                  # Without them the task's project/product link decides; a
                                                  # code-changing task with nothing linked is refused with a
                                                  # question. A queued task resolves at run time.
                                                  # --engine (spawn and queue both) is the per-task escape hatch —
                                                  # secondary to Settings > Engine > Workers, which decides for
                                                  # every task that doesn't name one. Unknown/unavailable falls
                                                  # back to Claude, visible on the record as platform_fallback.
    python -m vori.taskctl run <label>           # spawn a queued task now
    python -m vori.taskctl edit <label> [--title <t>] [--role <r>] [--priority low|normal|high] [--project <p> [--task <line-id>]] [--due <YYYY-MM-DD>] [prompt...]
                                                  # amend a queued brief in place; only queued, refuses loudly otherwise
    python -m vori.taskctl delete <label>        # drop a task record from the board — never its branch or worktree
    python -m vori.taskctl done <label>          # check off your own reminder
    python -m vori.taskctl list
    python -m vori.taskctl delivery [<label>]
                                                  # did the work reach the integration branch?
                                                  # Merging IS delivery (vori/delivery.py): this is
                                                  # the answer the board's "undelivered" nudge is
                                                  # built on. One label checks that task live; bare
                                                  # `delivery` runs one bounded refresh pass and
                                                  # lists every terminal task
                                                  # that is not merged.
    python -m vori.taskctl login                 # which engines are held
    because their login expired
    python -m vori.taskctl login retry [engine]  # logged back in: start the
    held lanes and the ones that died on it
    python -m vori.taskctl worktrees      # what the janitor holds, and why
    python -m vori.taskctl worktrees sweep  # reap what's safe right now, not next tick
    python -m vori.taskctl query <label>
    python -m vori.taskctl send <label> <text...>   # a lane that finished in
    the last LANE_REUSE_WINDOW_S reopens on its own session
    python -m vori.taskctl interrupt <label>
    python -m vori.taskctl cancel <label>        # halt a running task, or drop
    a queued one (archived)
    python -m vori.taskctl loose-ends list           # finished work nobody has
    closed out yet (yours to settle, not the user's)
    python -m vori.taskctl loose-ends close <label> <note...>  # say what
    happened, close it out
    python -m vori.taskctl loose-ends count          # how many are sitting,
    without the whole listing
                                                  # (`attention
                                                  # list|close|count` still
                                                  # work as aliases)
    python -m vori.taskctl attention raise --action "<verb ...>" [--why "..."]
    [--goal <stream|project>] [--ref <where>] [--due <iso>] [--done-when <cond>]
                                                  # an ACTION only they can
                                                  # take, written as that
                                                  # action; refuses a report
    python -m vori.taskctl attention items           # what the user sees, ranked
    python -m vori.taskctl attention resolve <id> <note...>   # done; the note
    says how you know
    python -m vori.taskctl attention drop <id> <reason...>    # not needed after all
    python -m vori.taskctl attention snooze <id> <iso time>
    python -m vori.taskctl attention merge <id> <into-id>
    python -m vori.taskctl attention stats           # closes in the last 7
    days, by who closed and by source
    python -m vori.taskctl machine tail [-n 40]      # newest N rows off the
    machine ledger
    python -m vori.taskctl machine since <iso|pause> # everything since a time,
    or since the open pause marker
    python -m vori.taskctl machine ack               # move the cursor to now
    (informational — never asks)
    python -m vori.taskctl review open <label>   # take the review surface
    (task or "work review")
    python -m vori.taskctl review accept [summary...]
    python -m vori.taskctl review abandon        # undo the review's own rewrites
    python -m vori.taskctl review defer          # "not now" — parks it,
    undecided, until reopened
    python -m vori.taskctl review comments [hold|live]   # no arg: list the
    user's open comments; else set the mode
    python -m vori.taskctl review comment <id> focus|discussed
                                                  # ("not-now" is accepted as a synonym)
    python -m vori.taskctl narrate <label> on|off
    python -m vori.taskctl model <tier>          # retier the MAIN session
    python -m vori.taskctl capability ensure <id> [--again]
                                                  # install a missing
                                                  # capability (`browse`) or
                                                  # tool (`codex`, `node`):
                                                  # asks the user first, in
                                                  # words built from the
                                                  # manifest; --again only
                                                  # after the user said no and
                                                  # then asked for it themselves
    python -m vori.taskctl conversation fresh    # start a clean conversation —
    only when the user
                                                  # asks; lands at the next
                                                  # real gap, never mid-turn,
                                                  # and carries nothing over
    python -m vori.taskctl eagerness             # read the current turn-taking
    eagerness
    python -m vori.taskctl eagerness get         # same as above
    python -m vori.taskctl eagerness set <value-or-phrase...>
                                                  # e.g. "0.85", "more
                                                  # patient", "much more eager"
    python -m vori.taskctl show <label>          # open that worker's panel
    python -m vori.taskctl show-component <json> # one rich component → browser
    scratchpad
    python -m vori.taskctl page check <file>|--stdin       # validate a
    scratchpad page, save nothing
    python -m vori.taskctl page save <file>|--stdin [--task <label>]  #
    validate and store; Ginu is told
    python -m vori.taskctl page list | get <id> [--anchor <id>]       # stored
    pages; a page's plain text
    python -m vori.taskctl page show <id>                  # a page into the
    scratchpad; prints its outline
    python -m vori.taskctl page player play [<id>] [--from <seconds|chapter>] |
    pause | seek <seconds|chapter> | stop | status
    python -m vori.taskctl page guide [voice|build]        # how to use pages
    (voice) or build one (build)
    python -m vori.taskctl page new code-review <file|->   # a template to
    start a page from
    python -m vori.taskctl hide [<label>]        # collapse panels (or one)
    python -m vori.taskctl remote open <duration>  # e.g. "45m", "two hours"
    python -m vori.taskctl remote extend <duration>  # top up while
    WAITING/CONNECTED/DROPPED — never drops the peer
    python -m vori.taskctl remote off
    python -m vori.taskctl remote status
    python -m vori.taskctl work list                      # products, projects,
    the active one
    python -m vori.taskctl work product <name> [--desc <text>] [--repo
    <remote>]... [--package <name>]... [--doc <id>]... [--pipeline <id>]...
    [--custom <id>]... python -m vori.taskctl work project <name> [--product
    <slug>] [--problem <one paragraph>] python -m vori.taskctl work write
    <projects/slug|products/slug> <file.md> (--from <path> | <text...>) python
    -m vori.taskctl work artifact <product>
    <repo|package|doc|pipeline|dashboard|test-suite|custom> <identity> [--path
    <local>] python -m vori.taskctl work artifact-edit <product> <identity>
    [--kind <k>] [--identity <new>] [--path <local>] python -m vori.taskctl
    work artifact-delete <product> <identity> python -m vori.taskctl work
    project-edit <slug> [--name <n>] [--product <slug>|--standalone] [--problem
    <text>] [--repo <identity>]
    python -m vori.taskctl work task-delete <project> <task_line_id>   # one
    task row, by id from `work list`; ask the user first
    python -m vori.taskctl work delete <projects/slug|products/slug>   #
    scope-deep, one commit; ask the user first
    python -m vori.taskctl work archive <projects/slug|products/slug> [--restore]
    python -m vori.taskctl work complete|cancel|reopen <project-slug>  #
    outcome, not task completion
    python -m vori.taskctl work active [<project>|--none]  # D10: one per machine
    python -m vori.taskctl work review <project> <research|requirements|design|tasks>
    python -m vori.taskctl work open <project> <stage> | open products/<slug> |
    open projects/<slug>   # into the scratchpad
    python -m vori.taskctl work stream list [--all]        # the register of
    owned work; --all includes done
    python -m vori.taskctl work stream own <name> [--done-when <text>]   #
    never refuses; warns past twelve
    python -m vori.taskctl work stream park|done|touch [<name>]          # no
    name = the active stream
    python -m vori.taskctl work stream done <name> --why <text> --judgement   #
    your own call — say it out loud
    python -m vori.taskctl work stream touch <name> --note <one line>
    python -m vori.taskctl work stream show <name> | promote <name>
    python -m vori.taskctl docs list                     # pages shipped with
    the package (About renders them)
    python -m vori.taskctl docs get <id>
    python -m vori.taskctl help list                     # the app's own guide,
    read on demand
    python -m vori.taskctl help search <words…>          # top five blocks:
    slug, block, snippet
    python -m vori.taskctl help get <slug>[#block]       # an article, or one
    block, as markdown
    python -m vori.taskctl help surface <key>            # an info panel's copy
    and its guide article
    python -m vori.taskctl ext list [--kind <kind>]      # every extension
    item, or one kind's
    python -m vori.taskctl ext show <kind>:<slug>        # one item in full
    python -m vori.taskctl ext integration create <json>  # {name,
    integration_kind: "mcp"|"command",
                                                          #  use_when, mcp:{…}
                                                          #  | probe:{…}+repair:{…},
                                                          #  secrets:[{key, env_var, required, hint}], notes}
                                                          # secrets are SLOTS. A credential VALUE is refused
                                                          # here under every name — paste it on the screen
    python -m vori.taskctl ext integration edit <slug> <json>   # a patch; slug and kind cannot change
    python -m vori.taskctl ext integration delete <slug>  # the definition. Keychain entries survive it —
                                                          # `secret clear` is the verb for those
    python -m vori.taskctl ext integration enable <slug>
    python -m vori.taskctl ext integration disable <slug>
    python -m vori.taskctl ext integration probe <slug>   # run its check now
    python -m vori.taskctl ext integration repair <slug>  # run its fix, then check again
    python -m vori.taskctl ext integration reconnect <slug> [--confirm]
                                                          # armed: it takes running servers down, so a bare
                                                          # call says what it would do and waits for --confirm
    python -m vori.taskctl ext integration secret status <slug>          # which credentials are set — never a value
    python -m vori.taskctl ext integration secret set <slug> <key>       # takes no value: say it on the screen (IN-12)
    python -m vori.taskctl ext integration secret clear <slug> <key>
    python -m vori.taskctl ext surface create <json>     # {name, use_when, inputs, template, styles, notes}
    python -m vori.taskctl ext surface edit <slug> <json>  # a patch over any of the above
    python -m vori.taskctl ext surface delete <slug>
    python -m vori.taskctl ext surface enable <slug>
    python -m vori.taskctl ext surface disable <slug>
    python -m vori.taskctl ext skill create <json>       # {name, use_when, body, products}
    python -m vori.taskctl ext skill edit <slug> <json>  # a patch: name, use_when, body, products, enabled
    python -m vori.taskctl ext skill delete <slug>       # the whole directory, resource files and all
    python -m vori.taskctl ext skill enable <slug>
    python -m vori.taskctl ext skill disable <slug>
    python -m vori.taskctl ext skill install <json>      # {text|url|path, use_when?} — one source only.
                                                          # A source with no use-when writes NOTHING and
                                                          # comes back proposed with a drafted one; call
                                                          # again with use_when set to accept it (SK-13)
    python -m vori.taskctl ext skill export <slug> [<path>]  # native SKILL.md, no vori: block. A skill with
                                                          # resource files exports as a zip and needs a path
    python -m vori.taskctl ext skill scan [<root>...]    # read-only: <root>/.claude/skills/*/SKILL.md
    python -m vori.taskctl ext skill adopt <repo> <slug> # copy one found skill into the vault, verbatim
    python -m vori.taskctl ext agent create <json> [--accept]   # {name, description, use_when, tier, mandate…}
                                                          # without --accept nothing is written: the drafted
                                                          # use-when and body come back to be shown first
    python -m vori.taskctl ext agent edit <slug> <json>  # a patch over the envelope — never the body
    python -m vori.taskctl ext agent body-edit <slug>    # opens the body on the review surface, as the screen does
    python -m vori.taskctl ext agent delete <slug>
    python -m vori.taskctl ext agent enable <slug>
    python -m vori.taskctl ext agent disable <slug>
    python -m vori.taskctl ext agent install <json>      # {text|url|path, use_when?} — same proposal gate
    python -m vori.taskctl ext pack export <json>         # {name, description, source, selection}
                                                           # selection omitted = everything, tick-all-by-default
    python -m vori.taskctl ext pack install <json>        # {pack: <vori.pack bundle>, resolutions}
    python -m vori.taskctl ext pack list
    python -m vori.taskctl ext pack show <slug>
    python -m vori.taskctl ext pack remove <slug> [--items remove] [--confirm]
                                                           # plain remove keeps every item; --items remove
                                                           # is loud — call it once to see what it would
                                                           # delete, again with --confirm to carry it out
    python -m vori.taskctl ext trigger create <json>     # {name, use_when, trigger_source, condition?, action}
                                                           # one-off: trigger_source {kind: "at", at:
                                                           # "2026-10-13T15:00:00+01:00", grace_s?: 900,
                                                           # catch_up?} — fires once, then reads done
                                                           # a task action needs action.project (a project
                                                           # that links a repo) — refused without it
    python -m vori.taskctl ext trigger edit <slug> <json>  # a patch over any of the above
    python -m vori.taskctl ext trigger delete <slug>
    python -m vori.taskctl ext trigger enable <slug>
    python -m vori.taskctl ext trigger disable <slug>
    python -m vori.taskctl ext hook create <json>        # {name, use_when, event, timeout_s?, action}
    python -m vori.taskctl ext hook edit <slug> <json>   # a patch over any of the above
    python -m vori.taskctl ext hook delete <slug>
    python -m vori.taskctl ext hook enable <slug>
    python -m vori.taskctl ext hook disable <slug>
    python -m vori.taskctl ext hook list                 # hooks only — never the watch-source triggers
    python -m vori.taskctl ext vocab add <json>          # {written, spoken?, hear?, bias?, priority?, note?}
    python -m vori.taskctl ext vocab edit <slug> <json>  # a patch over any of the above
    python -m vori.taskctl ext vocab remove <slug>
    python -m vori.taskctl ext vocab list
    python -m vori.taskctl ext workflow create <json>    # {name, use_when, description?, inputs?, outputs?, vars?}
                                                          # every new workflow is created disabled (decision 10a)
    python -m vori.taskctl ext workflow edit <slug> <json>  # a patch over any of the above
    python -m vori.taskctl ext workflow delete <slug>
    python -m vori.taskctl ext workflow enable <slug>
    python -m vori.taskctl ext workflow disable <slug>
    python -m vori.taskctl ext workflow run <slug> [<inputs-json>]   # start a run; the workflow must be enabled
    python -m vori.taskctl ext workflow runs [<slug>]                # every run, newest first, optionally one workflow's
    python -m vori.taskctl ext workflow status <run-id>              # one run: status, cursor, error, step history
    python -m vori.taskctl ext workflow answer <text> [--run <run-id>]  # answer the run waiting on a checkpoint
    python -m vori.taskctl ext workflow resume <run-id> [--next <step>]  # pick a stopped run back up
    python -m vori.taskctl ext workflow pause <run-id> [--now]     # hold after the step in flight; --now stops it part-way, its branch kept
    python -m vori.taskctl ext workflow cancel <run-id> [reason…]
    python -m vori.taskctl ext workflow note <run-id> <text…>       # a standing rule for the run: every agent/skill step that starts later is briefed with it
    python -m vori.taskctl ext workflow propose <file>              # a lane's way to add a workflow: the whole definition (YAML or JSON), checked in full, stored for review — nothing runs
    python -m vori.taskctl ext workflow proposals                    # open proposals, newest first
    python -m vori.taskctl ext workflow proposal-show <slug>         # one proposal: definition, warnings, what it uses, its hash
    python -m vori.taskctl ext workflow proposal-withdraw <slug>     # the proposing task takes its own back
    python -m vori.taskctl ext workflow proposal-accept <slug> --hash <hash>  # the user only: create it, switched off; the hash is the one reviewed
    python -m vori.taskctl ext workflow proposal-reject <slug> [reason…]      # the user only: drop it; the reason goes to the task's news
    python -m vori.taskctl ext workflow step add <slug> <json>       # a step {id, kind, …} — one of the ten kinds
    python -m vori.taskctl ext workflow step edit <slug> <step-id> <json>  # a patch over that step
    python -m vori.taskctl ext workflow step delete <slug> <step-id>
    python -m vori.taskctl ext workflow step move <slug> <step-id>   # re-point what reaches it; entry point if bare
    python -m vori.taskctl ext audit [--area <a>]…       # one read-only pass over every area; changes nothing
    python -m vori.taskctl ext migrate status [--kind <k>]           # what would move to today's format
    python -m vori.taskctl ext migrate apply [--kind <k>] [--dry-run]  # bring it forward; --dry-run writes nothing
    python -m vori.taskctl memory search <text...> [--scope <scope>]
    python -m vori.taskctl memory read <id>
    python -m vori.taskctl memory history <id>            # the supersession chain — why a belief is held
    python -m vori.taskctl memory remember --scope <scope> --title <text> [--kind fact|assumption] [--body <text>]
    python -m vori.taskctl memory edit <id> --body <text...>   # a correction — say it, don't type it on the screen
    python -m vori.taskctl memory forget <id>
    python -m vori.taskctl memory confirm <id>            # an assumption becomes a fact
    python -m vori.taskctl memory thread <id> [open|closed]   # a personal thread finished — not the same as confirming it
    python -m vori.taskctl memory reindex                 # rebuild the search index without a restart
    python -m vori.taskctl memory dreamer                 # run a pass now — it rewrites memory, so it asks first
    python -m vori.taskctl permissions log [--label X] [--n 20]  # what was allowed, denied or asked, newest last
    python -m vori.taskctl commands                      # every session command, with its description and tier
    python -m vori.taskctl command <name> [argument...]  # run one, e.g. `command permission edit`

Output is JSON on one line: made for the model that called it, not for eyes.
`command` is the one verb here whose permission depends on WHICH command:
harmless ones (`help`, `show`, `diagnostics`…) run free, and anything that
swaps, restarts, mutes or ends the session parks in the ordinary permission
gate until the user says yes. Run `commands` first if you don't know — the tier
is in the listing, so the ask is never a surprise. See vori/commands.py.
"""

from __future__ import annotations

import json
import os
import socket
import sys
import time
from datetime import datetime, timezone

from . import ipc, loose_ends, pause as _pause
from .storage import logs as _logs, paths as _paths
from .workers import SOCKET_PATH

#: `ext skill …` and `ext agent …`, mirroring `vori/extensions/verbs.py`'s
#: own `SKILL_SUBS` / `AGENT_SUBS`. Duplicated on purpose: this module is a
#: thin CLI over a socket and importing the extensions package to parse an
#: argument would cost every `taskctl` call the whole area's import. The
#: two lists drifting apart is the failure that matters — a verb the
#: grammar advertises and this parser refuses — so
#: `scripts/test_extensions_skill_agent_doors.py` compares them.
_SKILL_SUBS: tuple[str, ...] = (
    "create", "edit", "delete", "enable", "disable",
    "install", "export", "scan", "adopt",
)
_AGENT_SUBS: tuple[str, ...] = (
    "create", "edit", "body-edit", "delete", "enable", "disable", "install",
)
#: `ext integration …`, mirroring `verbs.INTEGRATION_SUBS`, for the same
#: reason and compared by the same kind of drift check. `secret` and
#: `probe|repair|reconnect` are parsed beside these but are not in the
#: tuple: they are their own actions on the socket, not `integration-<sub>`.
_INTEGRATION_SUBS: tuple[str, ...] = (
    "create", "edit", "delete", "enable", "disable",
)
#: The three that run something rather than edit a definition. `on_ext`
#: names them without a prefix (`probe`, `reconnect`, `repair`), which is
#: why they are mapped rather than joined.
_INTEGRATION_RUN_SUBS: tuple[str, ...] = ("probe", "repair", "reconnect")

#: `ext trigger …`, mirroring `verbs.py`'s `_trigger_action` dispatch tuple.
#: `pause` is deliberately not here — it is the attention panel's own act,
#: never something this command line needs to type.
_TRIGGER_SUBS: tuple[str, ...] = ("create", "edit", "delete", "enable", "disable")
#: `ext hook …`, mirroring `_hook_action` — the same five plus `list`,
#: since a hook has no screen door of its own to list from (Finding 3).
_HOOK_SUBS: tuple[str, ...] = ("create", "edit", "delete", "enable", "disable", "list")
#: `ext vocab …`, mirroring `_vocab_action` — `add`/`edit`/`remove`/`list`,
#: the design's own names for this area (§4.2), not `create`/`delete`.
_VOCAB_SUBS: tuple[str, ...] = ("add", "edit", "remove", "list")
#: `ext workflow …`'s envelope CRUD, mirroring `_workflow_action`. The step
#: graph is a second word, parsed separately below — the same two-tier
#: shape `ext integration secret …` already has.
_WORKFLOW_SUBS: tuple[str, ...] = ("create", "edit", "delete", "enable", "disable")
_WORKFLOW_STEP_SUBS: tuple[str, ...] = ("add", "edit", "delete", "move")
#: Driving a run, not editing a definition — `_workflow_action`'s
#: `run|answer|resume|cancel` plus the two read-only doors `runs`/`status`.
_WORKFLOW_RUN_SUBS: tuple[str, ...] = (
    "run", "answer", "resume", "cancel", "runs", "status", "note",
    "pause")
#: Workflows proposed by agents (workflow redesign plan §5.3) —
#: `workflow_proposals.py` through `_workflow_action`.
_WORKFLOW_PROPOSAL_SUBS: tuple[str, ...] = (
    "propose", "proposals", "proposal-show", "proposal-withdraw",
    "proposal-accept", "proposal-reject")

#: Every top-level `ext <word> …` branch this parser dispatches on, EXCEPT
#: `list`/`show` — those two work with zero areas registered (`index.
#: _seed_verbs`) and are parsed unconditionally above, never gated by an
#: area's own registration. Everything else here should be exactly the
#: union of `index._KINDS` entries that carry a non-empty `actions` tuple
#: and `index._VERBS` entries whose name is a single top-level word (not
#: `"integration probe"`/`"integration secret"`, which are second words
#: under the existing `integration` branch, not branches of their own).
#: `scripts/test_extensions_cli_doors.py` compares this set against that
#: union — the drift this whole file exists to close (Finding 2): a kind
#: the grammar advertises with no branch here to reach it.
_EXT_KIND_WORDS: frozenset[str] = frozenset({
    "integration", "surface", "skill", "agent", "pack",
    "trigger", "hook", "vocab", "workflow", "audit", "migrate",
})


# -- `machine` (A6) -------------------------
#
# Unlike every other verb above, this one never touches the socket: `tail`
# and `since` are reads off A5's on-disk ledger (`vori/storage/machine.py`,
# one JSONL file per UTC day under `storage/logs.py`'s `machine/` kind) and
# `ack` is a write of a cursor timestamp — none of it needs a live session
# or its `WorkerPool`, so there is nothing for `VerbServer` to do here that
# reading the same files this CLI process already has access to would not
# do just as well. `since pause` resolves against the pause sentinel
# (`vori/pause.py`) directly — A4's `pause_at` is that same sentinel's value
# mirrored into the live session's in-memory slice, not a second source.
# Assumption 8 (Assumptions): this verb must
# never park behind a permission ask. `INFORMATIONAL` records that intent
# explicitly so a test can pin it as a regression guard; the actual
# enforcement is `vori.permissions`'s shell classifier, which already
# falls through every `taskctl machine ...` invocation to a tier that
# never blocks (there is nothing here for it to specially recognise, and
# that absence is itself the safe default — see `commands.py`'s own
# "unlisted means" rule work the other way for session commands).
INFORMATIONAL = "informational"
VERB_TIERS: dict[str, str] = {"machine": INFORMATIONAL}

#: Where `ack` persists the cursor — a plain sibling of `pause.json`, not a
#: second copy of `MachineChannelSlice.cursor` (that field is in-memory only
#: today; wiring a runtime pen for it is a later task's job, per `vori/ui.py`
#: beside `self.machine`). This file is this CLI's own bookkeeping so `ack`
#: means something even when no session is running to hold it.
_CURSOR_FILE = "machine_cursor.json"


def _cursor_path() -> str:
    return str(_paths.home() / _CURSOR_FILE)


def _read_cursor() -> float:
    try:
        with open(_cursor_path(), encoding="utf-8") as fh:
            row = json.load(fh)
    except (OSError, ValueError):
        return 0.0
    try:
        return float(row.get("cursor") or 0.0)
    except (TypeError, ValueError, AttributeError):
        return 0.0


def _write_cursor(value: float) -> None:
    from .state import disk as _disk
    _disk.write_json_atomic(_cursor_path(), {"cursor": float(value)}, indent=None)


def _machine_day_files() -> list[str]:
    """Every `machine/<day>.jsonl` that exists, oldest first — the rel path
    shape `storage/machine.py`'s `path_for` defines, read here rather than
    imported because this file only ever needs to *list* them, not name
    one, and `storage.logs` has no by-kind directory listing of its own."""
    root = _paths.logs() / "machine"
    if not root.is_dir():
        return []
    return sorted(p.relative_to(_paths.logs()).as_posix()
                  for p in root.glob("*.jsonl"))


def _row_epoch(row: dict) -> float:
    try:
        return datetime.strptime(str(row.get("at", "")),
                                 "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=timezone.utc).timestamp()
    except ValueError:
        return 0.0


def _machine_tail_rows(n: int) -> list[dict]:
    n = max(0, n)
    rows: list[dict] = []
    for rel in reversed(_machine_day_files()):
        if len(rows) >= n:
            break
        chunk = []
        for ln in _logs.tail(rel, n - len(rows)):
            try:
                chunk.append(json.loads(ln))
            except json.JSONDecodeError:
                continue
        rows = chunk + rows
    return rows[-n:]


def _machine_since_rows(after_epoch: float) -> list[dict]:
    rows: list[dict] = []
    for rel in _machine_day_files():
        for ln in _logs.tail(rel, 1_000_000):
            try:
                row = json.loads(ln)
            except json.JSONDecodeError:
                continue
            if _row_epoch(row) >= after_epoch:
                rows.append(row)
    rows.sort(key=_row_epoch)
    return rows


def _resolve_since(value: str) -> tuple[bool, float, str]:
    """`<iso|pause>` → (ok, epoch seconds, error). `pause` reads the same
    on-disk sentinel A4's `pause_at` mirrors (`vori/pause.py`) — 0.0 when
    no pause is open, same as that field's own default."""
    v = (value or "").strip()
    if v.lower() == "pause":
        return True, _pause.read(), ""
    iso = v[:-1] + "+00:00" if v.endswith("Z") else v
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError as e:
        return False, 0.0, f"machine since: bad ISO time {v!r} — {e}"
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return True, dt.timestamp(), ""


def machine_verb(action: str, *, n: int = 40, since: str = "") -> dict:
    """The three actions, run locally — see the module comment above for
    why this never rides the socket like the other verbs."""
    if action == "tail":
        return {"ok": True, "rows": _machine_tail_rows(n)}
    if action == "since":
        ok, epoch, err = _resolve_since(since)
        if not ok:
            return {"ok": False, "error": err}
        return {"ok": True, "rows": _machine_since_rows(epoch), "since": epoch}
    if action == "ack":
        now = time.time()
        _write_cursor(now)
        return {"ok": True, "cursor": now}
    return {"ok": False, "error": "machine wants tail [-n <count>] | "
                                  "since <iso|pause> | ack"}


def budget(payload: dict) -> float:
    """How long to wait for THIS payload's answer.

    One blanket 15 s for every verb was a guess about hardware, and
    `/remeasure` does not fit in it — see `commands.TIMEOUTS` for the
    arithmetic . The verb declares its own
    budget beside its own tier; everything else keeps the number it had.
    """
    from . import commands

    if payload.get("verb") == "command":
        return commands.timeout_of(str(payload.get("name") or ""))
    if payload.get("verb") == "login":
        # a retry probes the CLI (up to its timeout) and then starts lanes
        return 90.0
    if payload.get("verb") == "capability":
        # Waits for the user's answer and then the install itself (Chromium's row
        # allows 900 s), so the default 15 s would always give up first.
        from .onboarding.capability_ask import ASK_TIMEOUT_S
        return ASK_TIMEOUT_S
    return commands.DEFAULT_TIMEOUT_S


def request(payload: dict, path: str = SOCKET_PATH,
            timeout: float | None = None) -> dict:
    s = ipc.connect(path, budget(payload) if timeout is None else timeout)
    try:
        s.sendall((json.dumps(payload) + "\n").encode())
        return json.loads(s.makefile("r").readline())
    finally:
        s.close()


def _desk_verb(rest: list[str]) -> int:
    """`desk migrate [--apply [--retire]]` — dry run unless `--apply`."""
    flags = set(rest[1:])
    if rest[:1] != ["migrate"] or not flags <= {"--apply", "--retire"}:
        print(json.dumps({"ok": False,
                          "error": "desk wants migrate [--apply [--retire]]"}))
        return 2
    from . import desk
    from .storage import paths
    try:
        reply = desk.import_tree(paths.home() / "notes",
                                 apply="--apply" in flags,
                                 retire="--retire" in flags)
    except desk.DeskWriteRefused as e:
        reply = {"ok": False, "error": str(e)}
    except desk.DeskUnavailable as e:
        reply = {"ok": False, "error": str(e)}
    print(json.dumps(reply, indent=2))
    return 0 if reply.get("ok") else 1


def _placement_flag(tok: str, value: str, payload: dict, verb: str) -> str:
    """`--store`/`--repo`/`--product` for spawn and queue. Returns an error
    sentence, or "" once the value is on the payload. `--repo` is made
    absolute HERE, against the caller's folder — the session that resolves
    it runs somewhere else."""
    if tok == "--store":
        value = value.strip().lower()
        if value not in ("repo", "desk"):
            return f"{verb} --store must be repo or desk, not {value!r}"
        payload["store"] = value
    elif tok == "--repo":
        payload["repo"] = os.path.abspath(os.path.expanduser(value))
    else:
        payload["product"] = value
    return ""


_WORK_USAGE: dict[str, str] = {
    "product": "usage: taskctl work product <name> [--desc <text>] [--repo <remote>]... "
               "[--package <name>]... [--doc <id>]... [--pipeline <id>]... [--custom <id>]...",
    "project": "usage: taskctl work project <name> [--product <slug>] [--problem <one paragraph>]",
}
_WORK_USAGE_ALL = ("usage: taskctl work list | stream | product <name> | project <name> | "
                   "write | artifact | artifact-edit | artifact-delete | project-edit | "
                   "task-delete | delete | archive | complete | cancel | reopen | active | "
                   "review | open   (see the taskctl docstring for each)")


def _dash_name_refusal(what: str, name: str) -> str:
    """A name that starts with '-' is a flag someone typed in the name's
    place (`work product --help` made a product called 'help').
    Returns the error sentence, or "" when the name is fine."""
    if name.startswith("-"):
        return (f"{what}: a name can't start with '-' (got {name!r}) — that is a "
                f"flag, not a name")
    return ""


def _permissions_verb(rest: list[str]) -> int:
    """`permissions log [--label X] [--n 20]` — the newest decisions, the
    same rows the Activity list shows, oldest first."""
    from . import permissions
    if not rest or rest[0] != "log":
        print(json.dumps({"ok": False, "error":
                          "usage: taskctl permissions log [--label X] [--n 20]"}))
        return 2
    label, n, args = "", 20, rest[1:]
    try:
        while args:
            flag = args.pop(0)
            if flag == "--label":
                label = args.pop(0)
            elif flag == "--n":
                n = max(1, min(100, int(args.pop(0))))
            else:
                raise ValueError(flag)
    except (IndexError, ValueError):
        print(json.dumps({"ok": False, "error":
                          "usage: taskctl permissions log [--label X] [--n 20]"}))
        return 2
    rows = permissions.recent_rows(n, label=label)
    print(json.dumps({"ok": True, "label": label or None, "rows": rows,
                      "mode": permissions.current_mode()}))
    return 0


def main(argv: list[str]) -> int:
    if not argv:
        print(json.dumps({"ok": False, "error": "usage: taskctl <verb> ..."}))
        return 2
    verb, rest = argv[0], argv[1:]
    if verb == loose_ends.VERB:
        # The disk queue under its new name (D9): the same three handlers the
        # old `attention list | close | count` reach.
        if not rest or rest[0] not in loose_ends.ACTIONS:
            print(json.dumps({"ok": False,
                              "error": f"{loose_ends.VERB} wants "
                                       "list | close <label> <note...> | count"}))
            return 2
        verb = "attention"
    if verb == "permissions":
        # Local: the permission log is a file, and "what did you let the
        # modelpick task do?" must be answerable from data even with no
        # session running (permission-modes design §6.2).
        return _permissions_verb(rest)
    if verb == "page":
        # Scratchpad pages (vori/pages/verbs.py). The file is read HERE, so
        # a builder sends content, never a path; `check` needs no session.
        from .pages import verbs as page_verbs
        req, why = page_verbs.parse_argv(rest, sys.stdin)
        if req is None:
            print(json.dumps({"ok": False, "error": why}))
            return 2
        if req["action"] in page_verbs.LOCAL:
            reply = page_verbs.handle(req)
            if req["action"] == "guide" and reply.get("ok"):
                print(reply["text"], end="")      # read as prose, not JSON
                return 0
            if req["action"] == "new" and reply.get("ok"):
                out = req["out"]
                if out == "-":
                    print(reply["fragment"], end="")
                    return 0
                try:
                    with open(out, "x", encoding="utf-8") as f:
                        f.write(reply["fragment"])
                except OSError as e:
                    reply = {"ok": False, "error": f"can't write {out}: {e}"}
                else:
                    reply = {"ok": True, "template": req["template"], "wrote": out}
            print(json.dumps(reply, ensure_ascii=False))
            return 0 if reply.get("ok") else 1
        payload: dict = req
    else:
        payload = {"verb": verb}
    if verb == "spawn":
        # the session that resolves placement runs somewhere else
        payload["cwd"] = os.getcwd()
    if verb in {"query", "interrupt", "cancel", "resume", "show",
                "delete"} and rest:
        payload["label"] = rest[0]
    elif verb == "comment" and len(rest) >= 2:
        payload["label"], payload["text"] = rest[0], " ".join(rest[1:])
    elif verb == "delivery":
        # Bare `delivery` is the whole stranded list; `delivery <label>` is
        # one task, checked live rather than read off the record.
        if rest:
            payload["label"] = rest[0]
    elif verb == "show-component":
        # the JSON may arrive as several argv tokens; parse HERE so a typo
        # fails at the caller with a real error, not at the socket
        raw = " ".join(rest)
        try:
            payload["component"] = json.loads(raw)
        except json.JSONDecodeError as e:
            print(json.dumps({"ok": False,
                              "error": f"show-component: bad JSON — {e}"}))
            return 2
    elif verb == "hide":
        # `hide` alone collapses everything; `hide <label>` closes one.
        if rest:
            payload["label"] = rest[0]
    elif verb == "model" and rest:
        payload["tier"] = rest[0]
    elif verb == "conversation" and rest:
        payload["action"] = rest[0]
    elif verb == "eagerness":
        # bare `eagerness` reads; `eagerness get` is the same thing spelled
        # out; `eagerness set <value-or-phrase...>` writes it live.
        if not rest or rest[0] == "get":
            payload["action"] = "get"
        elif rest[0] == "set" and len(rest) >= 2:
            payload |= {"action": "set", "value": " ".join(rest[1:])}
        else:
            print(json.dumps({"ok": False,
                              "error": "eagerness wants get, or set "
                                       "<value-or-phrase...>"}))
            return 2
    elif verb == "remote" and rest:
        payload["action"] = rest[0]
        if rest[0] in ("open", "extend") and len(rest) >= 2:
            # Joined back into one string: a spoken duration ("two hours")
            # arrives as separate argv tokens the same way any other
            # multi-word argument does.
            payload["duration"] = " ".join(rest[1:])
    elif verb == "narrate" and len(rest) >= 2:
        payload |= {"label": rest[0], "state": rest[1]}
    elif verb == "review" and rest:
        payload["action"] = "defer" if rest[0] == "not-now" else rest[0]
        if rest[0] == "comments":
            payload["label"] = rest[1] if len(rest) >= 2 else ""
        elif rest[0] == "comment":
            if len(rest) < 3 or rest[2] not in ("focus", "discussed"):
                print(json.dumps({"ok": False,
                                  "error": "review comment wants <id> "
                                           "focus|discussed"}))
                return 2
            payload |= {"action": f"comment-{rest[2]}", "label": rest[1]}
        elif rest[0] == "open" and len(rest) >= 2:
            payload["label"] = rest[1]
        elif rest[0] == "accept" and len(rest) >= 2:
            payload["summary"] = " ".join(rest[1:])
    elif verb == "profile" and rest:
        payload["action"] = rest[0]
        if rest[0] == "set" and len(rest) >= 3:
            payload |= {"key": rest[1], "value": " ".join(rest[2:])}
        elif rest[0] == "delete" and len(rest) >= 2:
            payload["key"] = rest[1]
    elif verb == "edit" and rest:
        # same grammar as queue: flags and the label may come in either
        # order, and everything left once they're consumed is the new
        # prompt. Every flag is optional here — unlike queue, this amends
        # whatever is given and leaves the rest of the record alone.
        label = ""
        while rest:
            tok = rest[0]
            if tok == "--task" and len(rest) >= 2:
                payload["task_line_id"], rest = rest[1].lstrip("^"), rest[2:]
                continue
            if tok in {"--title", "--role", "--priority",
                       "--project", "--due"} and len(rest) >= 2:
                payload[tok[2:]], rest = rest[1], rest[2:]
            elif tok.startswith("--"):
                print(json.dumps({"ok": False,
                                  "error": f"unknown flag for edit: {tok}"}))
                return 2
            elif not label:
                label, rest = tok, rest[1:]
            else:
                break
        if not label:
            print(json.dumps({"ok": False, "error": "edit wants a label"}))
            return 2
        payload["label"] = label
        if rest:
            payload["prompt"] = " ".join(rest)
    elif verb == "attention" and rest:
        action, rest = rest[0], rest[1:]
        payload["action"] = action
        if action == "close":
            if len(rest) < 2:
                print(json.dumps({"ok": False,
                                  "error": "attention close wants a label "
                                           "and a note"}))
                return 2
            payload |= {"label": rest[0], "note": " ".join(rest[1:])}
        elif action == "raise":
            flags = {"--why": "why", "--goal": "goal", "--ref": "ref",
                     "--due": "due", "--done-when": "done_when",
                     "--action": "text"}
            while rest and rest[0] in flags and len(rest) >= 2:
                payload[flags[rest[0]]], rest = rest[1], rest[2:]
            if rest:  # bare words are the action sentence
                payload["text"] = " ".join(rest)
            if not payload.get("text"):
                print(json.dumps({"ok": False,
                                  "error": "attention raise wants --action "
                                           "\"<verb ...>\""}))
                return 2
        elif action in {"resolve", "drop"}:
            if len(rest) < 2:
                print(json.dumps({"ok": False,
                                  "error": f"attention {action} wants an id "
                                           "and a note"}))
                return 2
            payload |= {"id": rest[0], "note": " ".join(rest[1:])}
        elif action == "snooze":
            if len(rest) != 2:
                print(json.dumps({"ok": False,
                                  "error": "attention snooze wants an id and "
                                           "an ISO time"}))
                return 2
            payload |= {"id": rest[0], "until": rest[1]}
        elif action == "merge":
            if len(rest) != 2:
                print(json.dumps({"ok": False,
                                  "error": "attention merge wants an id and "
                                           "the id to fold it into"}))
                return 2
            payload |= {"id": rest[0], "into": rest[1]}
        elif action not in {"list", "count", "items", "stats"}:
            print(json.dumps({"ok": False,
                              "error": "attention wants list | close "
                                       "<label> <note...> | count | raise | "
                                       "items | resolve | drop | snooze | "
                                       "merge | stats"}))
            return 2
    elif verb == "machine" and rest:
        action, rest = rest[0], rest[1:]
        payload["action"] = action
        if action == "tail":
            n = 40
            if rest:
                if len(rest) >= 2 and rest[0] == "-n":
                    try:
                        n = int(rest[1])
                    except ValueError:
                        print(json.dumps({"ok": False,
                                          "error": "machine tail -n wants "
                                                   "an integer"}))
                        return 2
                    rest = rest[2:]
                if rest:
                    print(json.dumps({"ok": False,
                                      "error": "machine tail wants nothing, "
                                               "or -n <count>"}))
                    return 2
            payload["n"] = n
        elif action == "since":
            if not rest:
                print(json.dumps({"ok": False,
                                  "error": "machine since wants an ISO "
                                           "time or 'pause'"}))
                return 2
            payload["since"] = rest[0]
        elif action != "ack":
            print(json.dumps({"ok": False,
                              "error": "machine wants tail [-n <count>] | "
                                       "since <iso|pause> | ack"}))
            return 2
    elif verb == "queue" and rest:
        # same grammar as spawn (title required, --project/--task shared)
        # plus queue-only flags (--executor, --priority, --source, --due);
        # a reminder is --executor me with the prompt optional
        label = ""
        while rest:
            tok = rest[0]
            if tok == "--task" and len(rest) >= 2:
                # the checkbox line this card IS, when the caller already
                # knows it — the door refuses a --project whose title
                # matches no open line, and names them so you can pick one
                payload["task_line_id"], rest = rest[1].lstrip("^"), rest[2:]
            elif tok in {"--role", "--executor", "--title", "--priority",
                         "--source", "--due", "--project"} and len(rest) >= 2:
                payload[tok[2:]], rest = rest[1], rest[2:]
            elif tok in {"--engine", "--platform"} and len(rest) >= 2:
                payload["platform"], rest = rest[1], rest[2:]
            elif tok in {"--store", "--repo", "--product"} and len(rest) >= 2:
                err = _placement_flag(tok, rest[1], payload, "queue")
                if err:
                    print(json.dumps({"ok": False, "error": err}))
                    return 2
                rest = rest[2:]
            elif tok.startswith("--"):
                print(json.dumps({"ok": False,
                                  "error": f"unknown flag for queue: {tok}"}))
                return 2
            elif not label:
                label, rest = tok, rest[1:]
            else:
                break
        if not label:
            print(json.dumps({"ok": False, "error": "queue wants a label"}))
            return 2
        if not str(payload.get("title", "")).strip():
            print(json.dumps({"ok": False,
                              "error": 'queue wants --title "<short '
                                       'human-readable name>"'}))
            return 2
        if not rest and payload.get("executor") != "me":
            print(json.dumps({"ok": False,
                              "error": "queue wants a prompt (or "
                                       "--executor me for a reminder)"}))
            return 2
        payload |= {"label": label, "prompt": " ".join(rest)}
    elif verb == "work" and rest:
        action, rest = rest[0], rest[1:]
        if action in ("--help", "-h"):
            print(_WORK_USAGE_ALL)
            return 0
        if rest[:1] in (["--help"], ["-h"]) and action in _WORK_USAGE:
            print(_WORK_USAGE[action])
            return 0
        payload["action"] = action
        kinds = ("repo", "package", "doc", "pipeline", "custom")
        if action == "product" and rest:
            err = _dash_name_refusal("work product", rest[0])
            if err:
                print(json.dumps({"ok": False, "error": err}))
                return 2
            payload["name"] = rest[0]
            rest = rest[1:]
            arts = []
            while rest:
                tok = rest[0]
                if tok == "--desc" and len(rest) >= 2:
                    payload["description"], rest = rest[1], rest[2:]
                elif tok in {f"--{k}" for k in kinds} and len(rest) >= 2:
                    arts.append({"kind": tok[2:], "identity": rest[1]})
                    rest = rest[2:]
                else:
                    print(json.dumps({"ok": False,
                                      "error": f"unknown flag for work product: {tok}"}))
                    return 2
            payload["artifacts"] = arts
        elif action == "project" and rest:
            err = _dash_name_refusal("work project", rest[0])
            if err:
                print(json.dumps({"ok": False, "error": err}))
                return 2
            payload["name"] = rest[0]
            rest = rest[1:]
            while rest:
                tok = rest[0]
                if tok in {"--product", "--problem"} and len(rest) >= 2:
                    payload[tok[2:]], rest = rest[1], rest[2:]
                else:
                    print(json.dumps({"ok": False,
                                      "error": f"unknown flag for work project: {tok}"}))
                    return 2
        elif action == "write" and len(rest) >= 3:
            payload["scope"], payload["file"] = rest[0], rest[1]
            if rest[2] == "--from" and len(rest) >= 4:
                try:
                    with open(rest[3], encoding="utf-8") as f:
                        payload["content"] = f.read()
                except OSError as e:
                    print(json.dumps({"ok": False, "error": f"cannot read {rest[3]}: {e}"}))
                    return 2
            else:
                payload["content"] = " ".join(rest[2:]).replace("\\n", "\n")
        elif action == "artifact" and len(rest) >= 3:
            payload |= {"product": rest[0], "kind": rest[1], "identity": rest[2]}
            if len(rest) >= 5 and rest[3] == "--path":
                payload["path"] = rest[4]
        elif action == "artifact-edit" and len(rest) >= 2:
            payload |= {"product": rest[0], "identity": rest[1]}
            rest = rest[2:]
            while len(rest) >= 2 and rest[0] in {"--kind", "--identity", "--path"}:
                key = {"--kind": "kind", "--identity": "new_identity", "--path": "path"}[rest[0]]
                payload[key], rest = rest[1], rest[2:]
        elif action == "artifact-delete" and len(rest) >= 2:
            payload |= {"product": rest[0], "identity": rest[1]}
        elif action == "project-edit" and rest:
            payload["slug"] = rest[0]
            rest = rest[1:]
            while rest:
                if rest[0] == "--standalone":
                    payload["product"], rest = "", rest[1:]
                elif len(rest) >= 2 and rest[0] in {"--name", "--product", "--problem", "--repo"}:
                    if rest[0] == "--name":
                        err = _dash_name_refusal("work project-edit --name", rest[1])
                        if err:
                            print(json.dumps({"ok": False, "error": err}))
                            return 2
                    payload[rest[0][2:]], rest = rest[1], rest[2:]
                else:
                    break
        elif action == "task-delete" and len(rest) >= 2:
            payload |= {"project": rest[0], "task_line_id": rest[1]}
        elif action == "delete" and rest:
            payload["scope"] = rest[0]
        elif action in ("complete", "cancel", "reopen") and len(rest) == 1:
            payload["project"] = rest[0]
        elif action == "archive" and rest:
            payload["scope"] = rest[0]
            payload["archived"] = "--restore" not in rest[1:]
        elif action == "active":
            payload["project"] = "" if not rest or rest[0] == "--none" else " ".join(rest)
        elif action == "review" and len(rest) >= 2:
            payload |= {"project": rest[0], "stage": rest[1]}
        elif action == "open" and rest:
            if "/" in rest[0]:
                payload["scope"] = rest[0]
            elif len(rest) >= 2:
                payload |= {"project": rest[0], "stage": rest[1]}
            else:
                print(json.dumps({"ok": False,
                                  "error": "work open wants <project> <stage>, "
                                           "products/<slug> or projects/<slug>"}))
                return 2
        elif action == "stream":
            # The register of owned work. This branch is a BUG FIX as much
            # as a feature: the session has had `_work_stream_verb` since
            # session-continuity step 5b, and every `work stream …` typed
            # at this CLI fell through to the usage error below, so the
            # door the model would use to record a commitment answered
            # "work wants list | product | …". Nothing had ever been owned.
            sub = rest[0] if rest else "list"
            rest = rest[1:]
            payload["sub"] = sub
            known = {"list", "own", "park", "done", "touch", "promote", "show"}
            if sub not in known:
                print(json.dumps({"ok": False,
                                  "error": "work stream wants " + " | ".join(
                                      sorted(known))}))
                return 2
            # Leading bare words are the name — "beta sign-in" reads the
            # same quoted or not, and a name is what the user actually says.
            words: list[str] = []
            while rest and not rest[0].startswith("--"):
                words.append(rest[0])
                rest = rest[1:]
            payload["name"] = " ".join(words)
            if sub in {"own", "promote"} and words:
                err = _dash_name_refusal(f"work stream {sub}", words[0])
                if err:
                    print(json.dumps({"ok": False, "error": err}))
                    return 2
            # Text flags take every word up to the NEXT flag, so
            # `--done-when the app signs in --judgement` needs no quoting
            # and still leaves `--judgement` visible.
            text_flags = {"--done-when": "done_when", "--why": "why",
                          "--note": "note"}
            while rest:
                tok = rest[0]
                if tok in text_flags:
                    rest = rest[1:]
                    value: list[str] = []
                    while rest and not rest[0].startswith("--"):
                        value.append(rest[0])
                        rest = rest[1:]
                    payload[text_flags[tok]] = " ".join(value)
                elif tok == "--all":
                    payload["all"], rest = True, rest[1:]
                elif tok == "--judgement":
                    payload["judgement"], rest = True, rest[1:]
                else:
                    print(json.dumps({"ok": False,
                                      "error": f"unknown flag for work stream "
                                               f"{sub}: {tok}"}))
                    return 2
            if sub in {"own", "promote", "show"} and not payload["name"]:
                print(json.dumps({"ok": False,
                                  "error": f"work stream {sub} wants a name"}))
                return 2
        elif action != "list":
            print(json.dumps({"ok": False,
                              "error": "work wants list | stream | product | project | write | "
                                       "artifact | artifact-edit | artifact-delete | project-edit | "
                                       "task-delete | delete | archive | complete | cancel | reopen | active | review | open"}))
            return 2
    elif verb == "docs" and rest:
        payload["action"] = rest[0]
        if rest[0] == "get":
            if len(rest) < 2:
                print(json.dumps({"ok": False, "error": "docs get wants an id"}))
                return 2
            payload["id"] = rest[1]
        elif rest[0] != "list":
            print(json.dumps({"ok": False, "error": "docs wants list | get <id>"}))
            return 2
    elif verb == "help" and rest:
        payload["action"] = rest[0]
        if rest[0] == "search":
            if len(rest) < 2:
                print(json.dumps({"ok": False, "error": "help search wants some words"}))
                return 2
            payload["query"] = " ".join(rest[1:])
        elif rest[0] in ("get", "surface"):
            if len(rest) != 2:
                print(json.dumps({"ok": False, "error": f"help {rest[0]} wants one "
                                  + ("<slug>[#block]" if rest[0] == "get" else "<info-panel key>")}))
                return 2
            payload["ref" if rest[0] == "get" else "key"] = rest[1]
        elif rest[0] != "list" or len(rest) > 1:
            print(json.dumps({"ok": False, "error": "help wants list | search <words> | get <slug>[#block] | surface <key>"}))
            return 2
    elif verb == "ext" and rest:
        action, rest = rest[0], rest[1:]
        payload["action"] = action
        if action == "list":
            if rest and rest[0] == "--kind" and len(rest) >= 2:
                payload["kind"] = rest[1]
            elif rest:
                print(json.dumps({"ok": False,
                                  "error": "ext list wants nothing, or --kind <kind>"}))
                return 2
        elif action == "show" and rest:
            payload["ref"] = rest[0]
        elif action == "integration" and rest:
            sub, rest = rest[0], rest[1:]
            if sub == "secret":
                # `secret set` takes no value, here or anywhere on this
                # socket: a credential value is never accepted by voice
                # (IN-12), so the only thing a value on this command line
                # could do is put a token in argv on its way to being
                # refused. The CRUD verbs below refuse one too, for the
                # same reason — a definition declares slots, never values.
                if len(rest) < 2:
                    print(json.dumps({"ok": False,
                                      "error": "ext integration secret wants "
                                               "status|set|clear <slug> [<key>]"}))
                    return 2
                op, rest = rest[0], rest[1:]
                if op not in ("status", "set", "clear"):
                    print(json.dumps({"ok": False,
                                      "error": "ext integration secret wants "
                                               "status|set|clear"}))
                    return 2
                payload["action"] = f"secret-{op}"
                payload["slug"] = rest[0]
                if op != "status":
                    if len(rest) < 2:
                        print(json.dumps({"ok": False,
                                          "error": f"ext integration secret {op} "
                                                   f"wants <slug> <key>"}))
                        return 2
                    payload["key"] = rest[1]
            elif sub in _INTEGRATION_RUN_SUBS:
                # `on_ext` names these three without an `integration-`
                # prefix — they run something rather than edit a definition
                # (`_probe_action`), so the action IS the sub-verb.
                if not rest:
                    print(json.dumps({"ok": False,
                                      "error": f"ext integration {sub} wants a slug"}))
                    return 2
                payload["action"] = sub
                payload["slug"] = rest[0]
                if "--confirm" in rest[1:]:
                    payload["confirm"] = True
            elif sub in _INTEGRATION_SUBS:
                payload["action"] = f"integration-{sub}"
                if sub == "create":
                    if not rest:
                        print(json.dumps({"ok": False,
                                          "error": "ext integration create wants "
                                                   "a JSON object"}))
                        return 2
                    try:
                        payload["fields"] = json.loads(" ".join(rest))
                    except json.JSONDecodeError as e:
                        print(json.dumps({"ok": False,
                                          "error": f"ext integration create: "
                                                   f"bad JSON — {e}"}))
                        return 2
                elif sub == "edit":
                    if len(rest) < 2:
                        print(json.dumps({"ok": False,
                                          "error": "ext integration edit wants "
                                                   "<slug> <json>"}))
                        return 2
                    payload["slug"], rest = rest[0], rest[1:]
                    try:
                        payload["patch"] = json.loads(" ".join(rest))
                    except json.JSONDecodeError as e:
                        print(json.dumps({"ok": False,
                                          "error": f"ext integration edit: "
                                                   f"bad JSON — {e}"}))
                        return 2
                else:
                    if not rest:
                        print(json.dumps({"ok": False,
                                          "error": f"ext integration {sub} wants "
                                                   f"a slug"}))
                        return 2
                    payload["slug"] = rest[0]
            else:
                print(json.dumps({"ok": False,
                                  "error": "ext integration wants "
                                           + "|".join(_INTEGRATION_SUBS)
                                           + " | " + "|".join(_INTEGRATION_RUN_SUBS)
                                           + " | secret status|set|clear"}))
                return 2
        elif action == "surface" and rest:
            # the JSON may arrive as several argv tokens; parse HERE, the
            # same `show-component` convention, so a typo fails at the
            # caller with a real error rather than at the socket
            sub, rest = rest[0], rest[1:]
            if sub not in ("create", "edit", "delete", "enable", "disable"):
                print(json.dumps({"ok": False,
                                  "error": "ext surface wants create <json> | "
                                           "edit <slug> <json> | delete <slug> | "
                                           "enable <slug> | disable <slug>"}))
                return 2
            payload["action"] = f"surface-{sub}"
            if sub == "create":
                if not rest:
                    print(json.dumps({"ok": False,
                                      "error": "ext surface create wants a JSON object"}))
                    return 2
                try:
                    payload["fields"] = json.loads(" ".join(rest))
                except json.JSONDecodeError as e:
                    print(json.dumps({"ok": False,
                                      "error": f"ext surface create: bad JSON — {e}"}))
                    return 2
            elif sub == "edit":
                if len(rest) < 2:
                    print(json.dumps({"ok": False,
                                      "error": "ext surface edit wants <slug> <json>"}))
                    return 2
                payload["slug"], rest = rest[0], rest[1:]
                try:
                    payload["patch"] = json.loads(" ".join(rest))
                except json.JSONDecodeError as e:
                    print(json.dumps({"ok": False,
                                      "error": f"ext surface edit: bad JSON — {e}"}))
                    return 2
            else:
                if not rest:
                    print(json.dumps({"ok": False,
                                      "error": f"ext surface {sub} wants a slug"}))
                    return 2
                payload["slug"] = rest[0]
        elif action in ("skill", "agent") and rest:
            # Both areas answer to the same five CRUD verbs plus an
            # install, so one branch rather than two near-identical ones.
            # `verbs.py` dispatches on `<kind>-<sub>`, which is what the
            # join below builds — `agent body-edit` keeps its inner hyphen
            # the same way `workflow step-add` does.
            subs = _SKILL_SUBS if action == "skill" else _AGENT_SUBS
            sub, rest = rest[0], rest[1:]
            if sub not in subs:
                print(json.dumps({"ok": False,
                                  "error": f"ext {action} wants "
                                           + "|".join(subs)}))
                return 2
            payload["action"] = f"{action}-{sub}"
            if sub in ("create", "install"):
                if action == "agent" and sub == "create":
                    # first or last, never plucked from the middle: the
                    # JSON may arrive as several argv tokens and one of
                    # them could legitimately read `--accept`
                    if rest and rest[0] == "--accept":
                        payload["accepted"], rest = True, rest[1:]
                    elif rest and rest[-1] == "--accept":
                        payload["accepted"], rest = True, rest[:-1]
                if not rest:
                    print(json.dumps({"ok": False,
                                      "error": f"ext {action} {sub} wants a "
                                               f"JSON object"}))
                    return 2
                try:
                    doc = json.loads(" ".join(rest))
                except json.JSONDecodeError as e:
                    print(json.dumps({"ok": False,
                                      "error": f"ext {action} {sub}: bad JSON — {e}"}))
                    return 2
                if not isinstance(doc, dict):
                    print(json.dumps({"ok": False,
                                      "error": f"ext {action} {sub} wants a "
                                               f"JSON object"}))
                    return 2
                if sub == "create":
                    payload["fields"] = doc
                else:
                    # an install's source is named on the request itself,
                    # not inside `fields` — it is not a field of the item
                    for key in ("text", "url", "path", "use_when", "products"):
                        if key in doc:
                            payload[key] = doc[key]
            elif sub == "edit":
                if len(rest) < 2:
                    print(json.dumps({"ok": False,
                                      "error": f"ext {action} edit wants "
                                               f"<slug> <json>"}))
                    return 2
                payload["slug"], rest = rest[0], rest[1:]
                try:
                    payload["patch"] = json.loads(" ".join(rest))
                except json.JSONDecodeError as e:
                    print(json.dumps({"ok": False,
                                      "error": f"ext {action} edit: bad JSON — {e}"}))
                    return 2
            elif sub == "scan":
                # no roots is not an error: the workspace is the default,
                # and `_skill_action` is the one place that decides what
                # the workspace is
                if rest:
                    payload["roots"] = list(rest)
            elif sub == "adopt":
                if len(rest) < 2:
                    print(json.dumps({"ok": False,
                                      "error": "ext skill adopt wants <repo> <slug>"}))
                    return 2
                payload["repo"], payload["slug"] = rest[0], rest[1]
            elif sub == "export":
                if not rest:
                    print(json.dumps({"ok": False,
                                      "error": "ext skill export wants a slug"}))
                    return 2
                payload["slug"] = rest[0]
                if len(rest) >= 2:
                    payload["to"] = rest[1]
            else:
                if not rest:
                    print(json.dumps({"ok": False,
                                      "error": f"ext {action} {sub} wants a slug"}))
                    return 2
                payload["slug"] = rest[0]
        elif action == "pack" and rest:
            sub, rest = rest[0], rest[1:]
            if sub not in ("export", "install", "list", "show", "remove"):
                print(json.dumps({"ok": False,
                                  "error": "ext pack wants export <json> | "
                                           "install <json> | list | show <slug> | "
                                           "remove <slug> [--items remove] "
                                           "[--confirm]"}))
                return 2
            payload["action"] = f"pack-{sub}"
            if sub in ("export", "install"):
                if not rest:
                    print(json.dumps({"ok": False,
                                      "error": f"ext pack {sub} wants a JSON object"}))
                    return 2
                try:
                    payload["fields"] = json.loads(" ".join(rest))
                except json.JSONDecodeError as e:
                    print(json.dumps({"ok": False,
                                      "error": f"ext pack {sub}: bad JSON — {e}"}))
                    return 2
            elif sub == "show":
                if not rest:
                    print(json.dumps({"ok": False, "error": "ext pack show wants a slug"}))
                    return 2
                payload["slug"] = rest[0]
            elif sub == "remove":
                if not rest:
                    print(json.dumps({"ok": False, "error": "ext pack remove wants a slug"}))
                    return 2
                payload["slug"], rest = rest[0], rest[1:]
                payload["items"] = False
                payload["confirm"] = False
                while rest:
                    if rest[0] == "--items" and len(rest) >= 2 and rest[1] == "remove":
                        payload["items"] = True
                        rest = rest[2:]
                    elif rest[0] == "--confirm":
                        payload["confirm"] = True
                        rest = rest[1:]
                    else:
                        print(json.dumps({"ok": False,
                                          "error": f"ext pack remove: unexpected "
                                                   f"{rest[0]!r}"}))
                        return 2
        elif action == "trigger" and rest:
            sub, rest = rest[0], rest[1:]
            if sub not in _TRIGGER_SUBS:
                print(json.dumps({"ok": False,
                                  "error": "ext trigger wants " + "|".join(_TRIGGER_SUBS)}))
                return 2
            payload["action"] = f"trigger-{sub}"
            if sub == "create":
                if not rest:
                    print(json.dumps({"ok": False,
                                      "error": "ext trigger create wants a JSON object"}))
                    return 2
                try:
                    payload["fields"] = json.loads(" ".join(rest))
                except json.JSONDecodeError as e:
                    print(json.dumps({"ok": False,
                                      "error": f"ext trigger create: bad JSON — {e}"}))
                    return 2
            elif sub == "edit":
                if len(rest) < 2:
                    print(json.dumps({"ok": False,
                                      "error": "ext trigger edit wants <slug> <json>"}))
                    return 2
                payload["slug"], rest = rest[0], rest[1:]
                try:
                    payload["patch"] = json.loads(" ".join(rest))
                except json.JSONDecodeError as e:
                    print(json.dumps({"ok": False,
                                      "error": f"ext trigger edit: bad JSON — {e}"}))
                    return 2
            else:
                if not rest:
                    print(json.dumps({"ok": False,
                                      "error": f"ext trigger {sub} wants a slug"}))
                    return 2
                payload["slug"] = rest[0]
        elif action == "hook" and rest:
            sub, rest = rest[0], rest[1:]
            if sub not in _HOOK_SUBS:
                print(json.dumps({"ok": False,
                                  "error": "ext hook wants " + "|".join(_HOOK_SUBS)}))
                return 2
            payload["action"] = f"hook-{sub}"
            if sub == "list":
                pass
            elif sub == "create":
                if not rest:
                    print(json.dumps({"ok": False,
                                      "error": "ext hook create wants a JSON object"}))
                    return 2
                try:
                    payload["fields"] = json.loads(" ".join(rest))
                except json.JSONDecodeError as e:
                    print(json.dumps({"ok": False,
                                      "error": f"ext hook create: bad JSON — {e}"}))
                    return 2
            elif sub == "edit":
                if len(rest) < 2:
                    print(json.dumps({"ok": False,
                                      "error": "ext hook edit wants <slug> <json>"}))
                    return 2
                payload["slug"], rest = rest[0], rest[1:]
                try:
                    payload["patch"] = json.loads(" ".join(rest))
                except json.JSONDecodeError as e:
                    print(json.dumps({"ok": False,
                                      "error": f"ext hook edit: bad JSON — {e}"}))
                    return 2
            else:
                if not rest:
                    print(json.dumps({"ok": False,
                                      "error": f"ext hook {sub} wants a slug"}))
                    return 2
                payload["slug"] = rest[0]
        elif action == "vocab" and rest:
            sub, rest = rest[0], rest[1:]
            if sub not in _VOCAB_SUBS:
                print(json.dumps({"ok": False,
                                  "error": "ext vocab wants " + "|".join(_VOCAB_SUBS)}))
                return 2
            payload["action"] = f"vocab-{sub}"
            if sub == "list":
                pass
            elif sub == "add":
                if not rest:
                    print(json.dumps({"ok": False,
                                      "error": "ext vocab add wants a JSON object"}))
                    return 2
                try:
                    payload["fields"] = json.loads(" ".join(rest))
                except json.JSONDecodeError as e:
                    print(json.dumps({"ok": False,
                                      "error": f"ext vocab add: bad JSON — {e}"}))
                    return 2
            elif sub == "edit":
                if len(rest) < 2:
                    print(json.dumps({"ok": False,
                                      "error": "ext vocab edit wants <slug> <json>"}))
                    return 2
                payload["slug"], rest = rest[0], rest[1:]
                try:
                    payload["patch"] = json.loads(" ".join(rest))
                except json.JSONDecodeError as e:
                    print(json.dumps({"ok": False,
                                      "error": f"ext vocab edit: bad JSON — {e}"}))
                    return 2
            else:
                if not rest:
                    print(json.dumps({"ok": False,
                                      "error": f"ext vocab {sub} wants a slug"}))
                    return 2
                payload["slug"] = rest[0]
        elif action == "workflow" and rest:
            sub, rest = rest[0], rest[1:]
            if sub == "step":
                if not rest or rest[0] not in _WORKFLOW_STEP_SUBS:
                    print(json.dumps({"ok": False,
                                      "error": "ext workflow step wants "
                                               + "|".join(_WORKFLOW_STEP_SUBS)}))
                    return 2
                step_sub, rest = rest[0], rest[1:]
                payload["action"] = f"workflow-step-{step_sub}"
                if not rest:
                    print(json.dumps({"ok": False,
                                      "error": f"ext workflow step {step_sub} wants "
                                               f"a slug"}))
                    return 2
                payload["slug"], rest = rest[0], rest[1:]
                if step_sub == "add":
                    if not rest:
                        print(json.dumps({"ok": False,
                                          "error": "ext workflow step add wants "
                                                   "<slug> <json>"}))
                        return 2
                    try:
                        payload["step"] = json.loads(" ".join(rest))
                    except json.JSONDecodeError as e:
                        print(json.dumps({"ok": False,
                                          "error": f"ext workflow step add: bad "
                                                   f"JSON — {e}"}))
                        return 2
                elif step_sub == "edit":
                    if len(rest) < 2:
                        print(json.dumps({"ok": False,
                                          "error": "ext workflow step edit wants "
                                                   "<slug> <step-id> <json>"}))
                        return 2
                    payload["step_id"], rest = rest[0], rest[1:]
                    try:
                        payload["patch"] = json.loads(" ".join(rest))
                    except json.JSONDecodeError as e:
                        print(json.dumps({"ok": False,
                                          "error": f"ext workflow step edit: bad "
                                                   f"JSON — {e}"}))
                        return 2
                else:
                    if not rest:
                        print(json.dumps({"ok": False,
                                          "error": f"ext workflow step {step_sub} "
                                                   f"wants <slug> <step-id>"}))
                        return 2
                    payload["step_id"] = rest[0]
            elif sub in _WORKFLOW_PROPOSAL_SUBS:
                payload["action"] = f"workflow-{sub}"
                if sub == "propose":
                    # Read HERE, in the caller's own process: the server never
                    # opens a path a lane names (plan §5.3 step 2).
                    if len(rest) != 1:
                        print(json.dumps({"ok": False,
                                          "error": "ext workflow propose wants <file>"}))
                        return 2
                    try:
                        with open(rest[0], "rb") as f:
                            raw = f.read(256 * 1024 + 1)
                        payload["text"] = raw.decode("utf-8")
                    except (OSError, UnicodeDecodeError) as e:
                        print(json.dumps({"ok": False,
                                          "error": f"ext workflow propose: cannot "
                                                   f"read {rest[0]}: {e}"}))
                        return 2
                elif sub != "proposals":
                    if not rest:
                        print(json.dumps({"ok": False,
                                          "error": f"ext workflow {sub} wants a slug"}))
                        return 2
                    payload["slug"], rest = rest[0], rest[1:]
                    if sub == "proposal-accept":
                        if rest[:1] != ["--hash"] or len(rest) < 2:
                            print(json.dumps({"ok": False, "error": (
                                "ext workflow proposal-accept wants <slug> --hash "
                                "<hash> — the hash proposal-show gave you")}))
                            return 2
                        payload["hash"] = rest[1]
                    elif sub == "proposal-reject" and rest:
                        payload["reason"] = " ".join(rest)
            elif sub in _WORKFLOW_RUN_SUBS:
                payload["action"] = f"workflow-{sub}"
                if sub == "runs":
                    if rest:
                        payload["slug"] = rest[0]
                elif not rest:
                    print(json.dumps({"ok": False, "error": (
                        "ext workflow answer wants <text> [--run <run-id>]"
                        if sub == "answer" else
                        f"ext workflow {sub} wants a "
                        + ("slug" if sub == "run" else "run-id"))}))
                    return 2
                elif sub == "run":
                    payload["slug"], rest = rest[0], rest[1:]
                    if rest:
                        try:
                            payload["inputs"] = json.loads(" ".join(rest))
                        except json.JSONDecodeError as e:
                            print(json.dumps({"ok": False,
                                              "error": f"ext workflow run: bad "
                                                       f"inputs JSON — {e}"}))
                            return 2
                elif sub == "answer":
                    if rest[0] == "--run" and len(rest) >= 3:
                        payload["run_id"], rest = rest[1], rest[2:]
                    payload["answer"] = " ".join(rest)
                elif sub == "resume":
                    payload["run_id"], rest = rest[0], rest[1:]
                    if rest[:1] == ["--next"] and len(rest) >= 2:
                        payload["next_step"] = rest[1]
                elif sub == "note":
                    payload["run_id"], rest = rest[0], rest[1:]
                    if not rest:
                        print(json.dumps({"ok": False, "error":
                                          "ext workflow note wants <run-id> <text>"}))
                        return 2
                    payload["text"] = " ".join(rest)
                elif sub == "cancel":
                    payload["run_id"], rest = rest[0], rest[1:]
                    if rest:
                        payload["reason"] = " ".join(rest)
                elif sub == "pause":
                    payload["run_id"], rest = rest[0], rest[1:]
                    if rest not in ([], ["--now"]):
                        print(json.dumps({"ok": False, "error":
                                          "ext workflow pause wants <run-id> [--now]"}))
                        return 2
                    if rest:
                        payload["now"] = True
                else:
                    payload["run_id"] = rest[0]
            elif sub in _WORKFLOW_SUBS:
                payload["action"] = f"workflow-{sub}"
                if sub == "create":
                    if not rest:
                        print(json.dumps({"ok": False,
                                          "error": "ext workflow create wants a "
                                                   "JSON object"}))
                        return 2
                    try:
                        payload["fields"] = json.loads(" ".join(rest))
                    except json.JSONDecodeError as e:
                        print(json.dumps({"ok": False,
                                          "error": f"ext workflow create: bad "
                                                   f"JSON — {e}"}))
                        return 2
                elif sub == "edit":
                    if len(rest) < 2:
                        print(json.dumps({"ok": False,
                                          "error": "ext workflow edit wants "
                                                   "<slug> <json>"}))
                        return 2
                    payload["slug"], rest = rest[0], rest[1:]
                    try:
                        payload["patch"] = json.loads(" ".join(rest))
                    except json.JSONDecodeError as e:
                        print(json.dumps({"ok": False,
                                          "error": f"ext workflow edit: bad "
                                                   f"JSON — {e}"}))
                        return 2
                else:
                    if not rest:
                        print(json.dumps({"ok": False,
                                          "error": f"ext workflow {sub} wants a "
                                                   f"slug"}))
                        return 2
                    payload["slug"] = rest[0]
            else:
                print(json.dumps({"ok": False,
                                  "error": "ext workflow wants "
                                           + "|".join(_WORKFLOW_SUBS
                                                      + _WORKFLOW_RUN_SUBS
                                                      + _WORKFLOW_PROPOSAL_SUBS)
                                           + " | step "
                                           + "|".join(_WORKFLOW_STEP_SUBS)}))
                return 2
        elif action == "audit":
            payload["action"] = "audit"
            areas: list[str] = []
            while rest:
                if rest[0] == "--area" and len(rest) >= 2:
                    areas.append(rest[1])
                    rest = rest[2:]
                else:
                    print(json.dumps({"ok": False,
                                      "error": f"ext audit: unexpected {rest[0]!r}"}))
                    return 2
            if areas:
                payload["areas"] = areas
        elif action == "migrate" and rest:
            sub, rest = rest[0], rest[1:]
            if sub not in ("status", "apply"):
                print(json.dumps({"ok": False,
                                  "error": "ext migrate wants status|apply "
                                           "[--kind <kind>] [--dry-run]"}))
                return 2
            payload["action"] = f"migrate-{sub}"
            while rest:
                if rest[0] == "--kind" and len(rest) >= 2:
                    payload["kind"] = rest[1]
                    rest = rest[2:]
                elif rest[0] == "--dry-run":
                    payload["dry_run"] = True
                    rest = rest[1:]
                else:
                    print(json.dumps({"ok": False,
                                      "error": f"ext migrate {sub}: unexpected "
                                               f"{rest[0]!r}"}))
                    return 2
        else:
            print(json.dumps({"ok": False,
                              "error": "ext wants list [--kind <kind>] | "
                                       "show <kind>:<slug> | integration "
                                       + "|".join(_INTEGRATION_SUBS) + "|"
                                       + "|".join(_INTEGRATION_RUN_SUBS)
                                       + "|secret status|set|clear | surface "
                                       "create|edit|delete|enable|disable | skill "
                                       + "|".join(_SKILL_SUBS) + " | agent "
                                       + "|".join(_AGENT_SUBS) + " | pack "
                                       "export|install|list|show|remove | trigger "
                                       + "|".join(_TRIGGER_SUBS) + " | hook "
                                       + "|".join(_HOOK_SUBS) + " | vocab "
                                       + "|".join(_VOCAB_SUBS) + " | workflow "
                                       + "|".join(_WORKFLOW_SUBS) + " | workflow step "
                                       + "|".join(_WORKFLOW_STEP_SUBS)
                                       + " | audit [--area <a>]… | migrate "
                                       "status|apply [--kind] [--dry-run]"}))
            return 2
    elif verb == "memory" and rest:
        action, rest = rest[0], rest[1:]
        payload["action"] = action
        if action == "search":
            if not rest:
                print(json.dumps({"ok": False, "error": "memory search wants text"}))
                return 2
            args = list(rest)
            if "--scope" in args:
                i = args.index("--scope")
                if i + 1 < len(args):
                    payload["scope"] = args[i + 1]
                    del args[i:i + 2]
                else:
                    del args[i]
            payload["text"] = " ".join(args)
        elif action in {"read", "history", "forget", "confirm"}:
            if not rest:
                print(json.dumps({"ok": False, "error": f"memory {action} wants an id"}))
                return 2
            payload["id"] = rest[0]
        elif action == "thread":
            # closing a personal thread. `closed` is the default because
            # that is what actually gets said out loud — reopening one is
            # rare enough to be worth spelling.
            if not rest:
                print(json.dumps({"ok": False,
                                  "error": "memory thread wants an id "
                                           "[open|closed]"}))
                return 2
            payload["id"] = rest[0]
            state = rest[1] if len(rest) > 1 else "closed"
            if state not in {"open", "closed"}:
                print(json.dumps({"ok": False,
                                  "error": f"memory thread state is open or "
                                           f"closed, not {state}"}))
                return 2
            payload["state"] = state
        elif action == "remember":
            while rest:
                tok = rest[0]
                if tok in {"--scope", "--title", "--kind", "--body", "--ref"} and len(rest) >= 2:
                    payload[tok[2:]], rest = rest[1], rest[2:]
                else:
                    print(json.dumps({"ok": False,
                                      "error": f"unknown flag for memory remember: {tok}"}))
                    return 2
            if not payload.get("scope") or not payload.get("title"):
                print(json.dumps({"ok": False,
                                  "error": "memory remember wants --scope and --title"}))
                return 2
        elif action == "edit":
            if len(rest) < 3 or rest[1] != "--body":
                print(json.dumps({"ok": False,
                                  "error": "memory edit wants <id> --body <text>"}))
                return 2
            payload["id"], payload["body"] = rest[0], " ".join(rest[2:])
        elif action not in {"reindex", "dreamer"}:
            print(json.dumps({"ok": False,
                              "error": "memory wants search | read | history | remember | "
                                       "edit | forget | confirm | thread | reindex | "
                                       "dreamer"}))
            return 2
    elif verb == "run" and rest:
        payload["label"] = rest[0]
    elif verb == "done" and rest:
        payload["label"] = rest[0]
    elif verb == "spawn" and len(rest) >= 2:
        # Flags may sit before OR after the label — the model writes both
        # orders, and the strict before-only parse silently folded
        # "--model haiku" into the prompt text (seen live : a
        # worker ran on the default tier with a polluted brief). Flags are
        # popped until the first token of actual prompt; everything after
        # that is prompt verbatim, so a brief that mentions "--model" as
        # prose is safe.
        label = ""
        while rest:
            tok = rest[0]
            if tok == "--model" and len(rest) >= 2:
                payload["model"], rest = rest[1], rest[2:]
            elif tok in {"--engine", "--platform"} and len(rest) >= 2:
                payload["platform"], rest = rest[1], rest[2:]
            elif tok == "--role" and len(rest) >= 2:
                payload["role"], rest = rest[1], rest[2:]
            elif tok == "--title" and len(rest) >= 2:
                payload["title"], rest = rest[1], rest[2:]
            elif tok == "--stream" and len(rest) >= 2:
                payload["stream"], rest = rest[1], rest[2:]
            elif tok == "--project" and len(rest) >= 2:
                payload["project"], rest = rest[1], rest[2:]
            elif tok == "--task" and len(rest) >= 2:
                # same binding as queue: the checkbox line this card IS,
                # when the caller already knows it — takes precedence over
                # title matching, and a --project that matches no open
                # line refuses the spawn rather than losing the link.
                payload["task_line_id"], rest = rest[1].lstrip("^"), rest[2:]
            elif tok == "--narrate":
                payload["narrate"] = True
                rest = rest[1:]
            elif tok in {"--store", "--repo", "--product"} and len(rest) >= 2:
                err = _placement_flag(tok, rest[1], payload, "spawn")
                if err:
                    print(json.dumps({"ok": False, "error": err}))
                    return 2
                rest = rest[2:]
            elif tok.startswith("--"):
                print(json.dumps({"ok": False,
                                  "error": f"unknown flag for spawn: {tok}"}))
                return 2
            elif not label:
                label, rest = tok, rest[1:]
            else:
                break
        if not label or not rest:
            print(json.dumps({"ok": False,
                              "error": "spawn wants a label and a prompt"}))
            return 2
        if not str(payload.get("title", "")).strip():
            # required at spawn: a title is written by the
            # spawner while the intent is fresh, never derived afterwards
            print(json.dumps({"ok": False,
                              "error": 'spawn wants --title "<short '
                                       'human-readable name>"'}))
            return 2
        payload |= {"label": label, "prompt": " ".join(rest)}
        # A VS Code tab's process carries its own id (`VORI_IDE`); a lane
        # spawned from there is that tab's, and its news goes back to it.
        tab = os.environ.get("VORI_IDE", "").strip()
        if tab:
            payload["ide"] = tab
        else:
            # A lane's process carries its own run id (`VORI_LANE`); the lane
            # it spawns records `lane:<run id>` as its origin.
            parent = os.environ.get("VORI_LANE", "").strip()
            if parent:
                payload["parent_lane"] = parent
    elif verb == "capability":
        # `capability ensure <id> [--again]` — the just-in-time install
        # (vori/onboarding/capability_ask.py). The permission gate reads the
        # same tokens to build the spoken question, so they stay literal.
        words = [t for t in rest if not t.startswith("--")]
        flags = [t for t in rest if t.startswith("--")]
        if len(words) != 2 or words[0] != "ensure" or set(flags) - {"--again"}:
            print(json.dumps({"ok": False,
                              "error": "capability wants: ensure <id> [--again]"}))
            return 2
        payload |= {"action": "ensure", "id": words[1],
                    "again": "--again" in flags}
    elif verb == "command" and rest:
        # `command <name> [argument…]` — the argument is joined back into
        # one string because that is what a slash command takes: `/rate
        # faster`, `/permission acceptEdits`, `/remote open two hours`.
        payload |= {"name": rest[0].lstrip("/"), "arg": " ".join(rest[1:])}
    elif verb == "send" and len(rest) >= 2:
        payload |= {"label": rest[0], "text": " ".join(rest[1:])}
    elif verb in {"allow", "deny"} and rest:
        # Answer a parked permission with no ambiguity. `send <label> yes`
        # also works, but only for a bare consent token; these never guess.
        payload |= {"label": rest[0], "text": " ".join(rest[1:])}
    elif verb == "login":
        # bare `login` shows what is on hold; `login retry [engine]` starts
        # it again once the CLI is logged back in.
        action = rest[0] if rest else "status"
        if action not in {"status", "retry"} or len(rest) > 2:
            print(json.dumps({"ok": False,
                              "error": "login wants nothing, or retry "
                                       "[engine]"}))
            return 2
        payload["action"] = action
        if len(rest) == 2:
            payload["platform"] = rest[1]
    elif verb == "worktrees" and rest:
        if rest[0] != "sweep":
            print(json.dumps({"ok": False,
                              "error": "worktrees wants sweep, or nothing "
                                       "to just list"}))
            return 2
        payload["action"] = "sweep"
    elif verb not in {"list", "worktrees", "commands", "desk", "page"}:
        print(json.dumps({"ok": False, "error": f"bad arguments for {verb}"}))
        return 2
    if verb == "desk":
        # Local too: the desk is plain files and git, and a migration must
        # work with no session running.
        return _desk_verb(rest)
    if verb == "machine":
        # Local, not the socket — see the module comment beside
        # `machine_verb` for why this verb has no `VerbServer` half.
        reply = machine_verb(payload.get("action", ""),
                             n=payload.get("n", 40),
                             since=payload.get("since", ""))
        print(json.dumps(reply))
        return 0 if reply.get("ok") else 1
    try:
        reply = request(payload)
    except (FileNotFoundError, ConnectionRefusedError):
        reply = {"ok": False,
                 "error": "no Ginu session is listening — is Ginu running?"}
    except (socket.timeout, TimeoutError):
        # The handler is not cancelled by this. Say so, in the reply, rather
        # than leaving the next reader to decide whether a TimeoutError means
        # the session is wedged it meant a `/remeasure` that
        # went on to work.
        waited = budget(payload)
        reply = {"ok": False, "timed_out_s": waited, "still_running": True,
                 "error": f"{verb} did not answer within {waited:.0f}s — the "
                          f"session is still working on it, and this client "
                          f"giving up does not cancel it. Check "
                          f"`taskctl machine tail` for how it ended."}
    print(json.dumps(reply))
    return 0 if reply.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
