/**
 * `/extensions/triggers/:slug/runs` (task 41 `runhistory`). The only
 * page-shaped screen Triggers has — its own detail is a modal ("four
 * fields and a status don't earn a page", `ExtensionDetail.tsx`), but a
 * run log does. This is a thin route wrapper: it owns the breadcrumb and
 * the trigger's own name, and hands `kind`/`slug` to the shared
 * `RunHistory`, which knows nothing about triggers specifically.
 *
 * No InfoIcon here on purpose — that key lives on the Triggers tab's own
 * area registration once it lands, and would be a stale reference on any
 * build where it hasn't yet.
 */
import { Page } from '../../components/Page';
import { PageHeader } from '../../components/Header';
import { useParams } from 'react-router-dom';
import { Breadcrumb } from '../../app/crumbs';
import { NotWired } from '../../components/NotWired';
import { useExtensions } from '../../store/slices';
import { useWired } from '../../store/wired';
import { RunHistory } from '../shared/RunHistory';

export function TriggerRunsScreen() {
  const { slug = '' } = useParams();
  const wired = useWired({ slices: ['extensions'] });
  const row = useExtensions((s) => s.data.triggers?.find((r) => r.slug === slug));

  if (!wired.wired) return <NotWired what="extensions · triggers · run history" />;

  return (
    <Page>
      <Breadcrumb />
      <PageHeader description="every time this trigger has fired, newest first">{row?.name || slug}</PageHeader>
      <RunHistory kind="trigger" slug={slug} />
    </Page>
  );
}
