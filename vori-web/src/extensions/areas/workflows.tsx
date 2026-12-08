/**
 * Workflows. The list lives at `/extensions/workflows` (`workflowlist`,
 * task 68), dispatched from `ExtensionsScreen.tsx`'s own `:tab` switch the
 * same way Triggers' list is — see areas/types.ts for why everything else
 * about this area (its routes, its crumbs, its info entry) is declared
 * once, here, instead of three shared files.
 *
 * Two routes of its own: the canvas at `/extensions/workflows/:slug`
 * (`workflowcanvas` task 69 for the read-only graph and inspector,
 * `workflowedit` task 70 for making both editable), the run history one level
 * below it and one run below that (workflow redesign phase R: its own list
 * and timeline on `ext.workflow_runs` / `ext.workflow_run`; Triggers keep
 * the shared `RunHistory`). All are registered generically through
 * `AREAS.flatMap` (App.tsx, crumbs.tsx), so this stays the only file that
 * changes.
 */
import { WorkflowCanvasScreen } from '../workflows/WorkflowCanvasScreen';
import { ProposalReviewScreen } from '../workflows/proposals/ProposalReviewScreen';
import { WorkflowRunsScreen } from '../workflows/WorkflowRunsScreen';
import { RunDetailScreen } from '../workflows/runs/RunDetailScreen';
import { runIdStart, absoluteText } from '../workflows/runModel';
import type { AreaRegistration } from './types';

const rootCrumbs = [
  { label: 'Extensions', to: '/extensions' },
  { label: 'workflows', to: '/extensions/workflows' },
];

export const workflowsArea = {
  key: 'workflows',
  infoSurface: 'extensions-workflows',
  askPhrase: 'How do workflows work?',
  docHeading: 'Extensions — Workflows',
  info: {
    title: 'Workflows',
    markdown: `A repeatable job, step by step, that can pause and resume.

- Each card shows what starts it, its steps and its last run.
- Open one for its canvas; click a step to read or edit it.
- **Run** starts it. **Pause** and **Stop the run** ask first.
- **Proposed by agents** holds workflows a task wrote for you.`,
  },
  routes: [
    { path: '/extensions/workflows/proposals/:slug', element: <ProposalReviewScreen /> },
    { path: '/extensions/workflows/:slug', element: <WorkflowCanvasScreen /> },
    { path: '/extensions/workflows/:slug/runs', element: <WorkflowRunsScreen /> },
    { path: '/extensions/workflows/:slug/runs/:runId', element: <RunDetailScreen /> },
  ],
  // Deepest first: `crumbsFor` takes the first route that matches, and
  // although `matchPath` is exact by default, ordering the pair this way
  // means the trail can never depend on that staying true.
  crumbs: [
    {
      path: '/extensions/workflows/:slug/runs/:runId',
      trail: (params: Record<string, string | undefined>) => {
        const id = decodeURIComponent(params.runId ?? '');
        const start = runIdStart(id);
        return [...rootCrumbs,
          { label: params.slug ?? '', to: `/extensions/workflows/${params.slug ?? ''}` },
          { label: 'runs', to: `/extensions/workflows/${params.slug ?? ''}/runs` },
          { label: start ? absoluteText(start) : id }];
      },
    },
    {
      path: '/extensions/workflows/proposals/:slug',
      trail: (params: Record<string, string | undefined>) =>
        [...rootCrumbs, { label: 'proposed' }, { label: params.slug ?? '' }],
    },
    {
      path: '/extensions/workflows/:slug/runs',
      trail: (params: Record<string, string | undefined>) =>
        [...rootCrumbs,
         { label: params.slug ?? '', to: `/extensions/workflows/${params.slug ?? ''}` },
         { label: 'runs' }],
    },
    {
      path: '/extensions/workflows/:slug',
      trail: (params: Record<string, string | undefined>) =>
        [...rootCrumbs, { label: params.slug ?? '' }],
    },
  ],
} satisfies AreaRegistration;
