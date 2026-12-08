/**
 * Four workflow definitions covering the shapes the canvas has to get
 * right: a plain sequence, a branch, a loop containing its body, and a
 * checkpoint sending back to an earlier step. Written against the real
 * on-disk envelope (`vori/extensions/workflows.py`'s writer — see any file
 * under `~/.vori/vault/extensions/workflows/`) so what the layout is tested
 * on is the shape it will actually meet.
 *
 * These are the layout test's inputs, not app fixtures: nothing here
 * reaches the store, and no screen imports this module — the canvas gets
 * its definition from `ext.read` and only from there.
 */
import type { WorkflowDefinition } from './graph';

/** Three steps, one after another — the shape most workflows are. */
export const SEQUENCE: WorkflowDefinition = {
  slug: 'morning-sweep',
  name: 'morning sweep',
  use_when: 'every morning, before work starts',
  enabled: true,
  start: 'gather',
  inputs: [],
  steps: [
    { id: 'gather', kind: 'agent', agent: 'analyst', mode: 'inline',
      prompt: 'what landed on main overnight?', next: 'summarise',
      timeout_s: 300, retry: { attempts: 2, backoff_s: 30 } },
    { id: 'summarise', kind: 'agent', agent: 'assistant', mode: 'inline',
      prompt: 'turn that into three lines', next: 'tell-user',
      set: { last_sweep: '{{run.started_at}}' } },
    { id: 'tell-user', kind: 'notify', message: '{{steps.summarise.text}}',
      channel: 'voice' },
  ],
};

/** A branch with two cases and an `else`, all three rejoining. */
export const BRANCH: WorkflowDefinition = {
  slug: 'triage-failure',
  name: 'triage a failure',
  use_when: 'a build goes red',
  enabled: false,
  start: 'look',
  steps: [
    { id: 'look', kind: 'agent', agent: 'analyst',
      prompt: 'read the failure and rate it', next: 'how-bad' },
    { id: 'how-bad', kind: 'branch',
      cases: [
        { when: { left: '{{steps.look.json.severity}}', op: 'is', right: 'high' }, next: 'wake-user' },
        { when: { left: '{{steps.look.json.severity}}', op: 'is', right: 'low' }, next: 'just-log' },
      ],
      else: 'open-a-task' },
    { id: 'wake-user', kind: 'notify', message: 'the build is red and it is bad',
      channel: 'voice', next: 'done' },
    { id: 'just-log', kind: 'notify', message: 'red build, low severity',
      channel: 'log', next: 'done' },
    { id: 'open-a-task', kind: 'agent', agent: 'specialist',
      prompt: 'fix the failing test', next: 'done' },
    { id: 'done', kind: 'stop', status: 'ok' },
  ],
};

/** A loop containing two steps, with a step before and after it. */
export const LOOP: WorkflowDefinition = {
  slug: 'review-each-repo',
  name: 'review each repo',
  use_when: 'weekly, across every repo',
  enabled: true,
  start: 'list-repos',
  steps: [
    { id: 'list-repos', kind: 'call', integration: 'gh', run: 'gh repo list --json name',
      next: 'each-repo' },
    { id: 'each-repo', kind: 'loop', over: '{{steps.list-repos.json.repos}}',
      mode: 'parallel', max: 20, parallel_max: 3, on_item_error: 'continue',
      next: 'wrap-up',
      body: [
        { id: 'scan', kind: 'agent', agent: 'reviewer',
          prompt: 'anything rotting in {{loop.item}}?', next: 'note-it' },
        { id: 'note-it', kind: 'agent', agent: 'assistant', mode: 'inline',
          prompt: 'one line on {{loop.item}}',
          append: { findings: '{{steps.note-it.text}}' } },
      ] },
    { id: 'wrap-up', kind: 'notify', message: '{{vars.findings}}', channel: 'voice' },
  ],
};

/** The one back-edge the model allows: a checkpoint's own output naming an
 *  earlier step ("revise, then show me again"). */
export const CHECKPOINT_RETURN: WorkflowDefinition = {
  slug: 'draft-the-post',
  name: 'draft the post',
  use_when: 'writing anything that goes out',
  enabled: false,
  start: 'draft',
  steps: [
    { id: 'draft', kind: 'agent', agent: 'specialist',
      prompt: 'draft it', next: 'show-user' },
    { id: 'show-user', kind: 'checkpoint', ask: 'good enough to send?',
      options: ['send it', 'revise'],
      outputs: { 'send it': 'publish', revise: 'draft' } },
    { id: 'publish', kind: 'call', integration: 'gh', run: 'gh gist create post.md',
      on_error: { route: 'step', step: 'draft' } },
  ],
};

export const SAMPLE_GRAPHS = { SEQUENCE, BRANCH, LOOP, CHECKPOINT_RETURN };
