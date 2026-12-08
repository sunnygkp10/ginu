/**
 * What an info panel's **Ask vori** button puts in the conversation (in-app
 * help design §6): a line that reads like a person typed it. The surface key
 * travels beside it as a structured field, never in the words, so the
 * brain resolves the panel with `taskctl help surface <key>`.
 *
 * Core surfaces are typed `Record<CoreInfoSurface, string>`, so a new one
 * without a phrase fails `tsc --noEmit` (part of `pnpm lint`); an Extensions
 * area carries its own required `askPhrase` in its registration, for the same
 * reason (`InfoSurface` itself widens to string through the area registry,
 * so a Record over it would enforce nothing). askPhrases.test.ts checks
 * every phrase is a real question. Phrases name the thing ("the scratchpad"),
 * never the product, so a rename leaves this file alone.
 */

import { AREAS } from '../extensions/areas';
import type { CoreInfoSurface, InfoSurface } from './content';

const CORE_PHRASES: Record<CoreInfoSurface, string> = {
  home: 'How do I get the most out of the conversation screen?',
  'work-projects': 'Can you walk me through how projects work?',
  'work-products': 'What is a product here, and how should I use one?',
  'work-project': 'How do I work on a single project here?',
  'work-product': 'What belongs on a product page?',
  'work-stage': 'What can I do with a stage file?',
  agents: 'How do I keep an eye on the agents that are running?',
  tasks: 'Can you explain how the task board works?',
  backlog: 'What is the backlog for, and how do I use it?',
  'tasks-history': 'What does the History tab show, and what do the statuses mean?',
  commands: 'How do commands work here?',
  scratchpad: 'Explain the scratchpad to me.',
  appearance: 'What can I change under Appearance?',
  memory: 'How does memory work, and how do I correct it?',
  engine: 'How do I choose and set up the engine?',
  updates: 'How do updates work?',
  shell: 'Can you walk me through the Shell screen?',
  search: 'What can I find with search?',
  remote: 'How does using this from my phone work?',
  settings: 'What can I set up in Settings?',
  connections: 'How do connections from another device work?',
  machine: 'What does the machine control do?',
  extensions: 'What are extensions, and where should I start?',
  'extensions-settings': 'What do the extension pack settings do?',
  'extensions-vocabulary': 'How do I teach it words it keeps mishearing?',
  'extensions-workflow-runs': 'How do I read what a workflow run did?',
  'onboarding-gate': 'What am I agreeing to here?',
  'onboarding-prereqs': 'What does this prerequisites check need from me?',
  'onboarding-engine': 'Which engine should I pick, and why?',
  'onboarding-import': 'What does importing from another CLI actually bring in?',
  'onboarding-finish': 'What happens once I finish setting up?',
  'settings-data': 'What is under Data, and what does each part do?',
  shortcuts: 'How do keyboard shortcuts work, and can I change them?',
  permissions: 'How do permissions work here?',
  profile: 'What is my profile used for?',
  voice: 'How do I tune the voice and how patient it is?',
  feedback: 'How do I report a bug well?',
  help: 'How do I find my way around the help?',
  attention: 'What lands under Attention, and what should I do with it?',
  'more-tab': 'What is on the More tab, and what do the rows do?',
  library: 'What do the Work and Memory cards on the Library tab show?',
  live: 'What do the cards on the Live tab tell me, and when should I tap one?',
  'vscode-chat': 'How does the VS Code chat work?',
};

/** Every surface's phrase. Read at call time, never at module load: the
 *  area registry reaches this module through an import cycle, and a
 *  top-level read can see AREAS before it is initialised (crumbs.tsx). */
export function askPhrases(): Record<InfoSurface, string> {
  return { ...CORE_PHRASES, ...Object.fromEntries(AREAS.map((area) => [area.infoSurface, area.askPhrase])) };
}
