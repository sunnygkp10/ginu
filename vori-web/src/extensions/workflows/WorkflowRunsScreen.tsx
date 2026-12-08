/**
 * `/extensions/workflows/:slug/runs` — the run history (workflow redesign
 * plan §4.1, phase R1). One row per run on `ext.workflow_runs`, newest
 * first. Triggers keep the shared `RunHistory`; this page is workflows
 * only and does not use it.
 */
import { Page } from '../../components/Page';
import { PageHeader } from '../../components/Header';
import { useParams } from 'react-router-dom';
import { Breadcrumb } from '../../app/crumbs';
import { InfoIcon } from '../../infopanel/InfoIcon';
import { NotWired } from '../../components/NotWired';
import { useExtensions } from '../../store/slices';
import { useWired } from '../../store/wired';
import { RunButton } from './runs/RunButton';
import { RunsList } from './runs/RunsList';

export function WorkflowRunsScreen() {
  const { slug = '' } = useParams();
  const wired = useWired({ slices: ['extensions'] });
  const row = useExtensions((s) => s.data.workflows?.find((r) => r.slug === slug));

  if (!wired.wired) return <NotWired what="extensions · workflows · run history" />;

  return (
    <Page>
      <div className="flex items-center gap-md">
        <Breadcrumb />
        <InfoIcon surface="extensions-workflow-runs" />
      </div>
      <PageHeader
        description="Every run, newest first"
        actions={row ? <RunButton slug={slug} enabled={row.enabled} /> : undefined}
      >
        {row?.name || slug}
      </PageHeader>
      <RunsList slug={slug} />
    </Page>
  );
}
