/**
 * Help (in-app help design §2): the website's guide, synced into the app
 * (`src/help/help.ts`) and rendered here offline — no second set of
 * articles. `/help` is the article list with a filter box; `/help/:slug`
 * opens one, and `#<block>` on that URL scrolls to a section (the same ids
 * `taskctl help get <slug>#<block>` takes).
 *
 * Desktop: list on the left, article on the right. Phone: the list, then
 * the article on its own route, back through the crumb. No diagrams,
 * visuals or wide tables reach this page — the sync drops them — so there
 * is no phone-only code path. Not in the rail: the door is the top bar's
 * Help link and the phone's Settings index.
 */

import { Page } from '../../components/Page';
import { SectionHeader } from '../../components/Header';
import { EmptyLine } from '../../components/EmptyState';
import { PageHeader } from '../../components/Header';
import { ArrowDownToLine, Bug, Compass, Keyboard, Search } from 'lucide-react';
import { useEffect, useMemo, useRef, useState } from 'react';
import { Link, useLocation, useNavigate, useParams } from 'react-router-dom';
import { Breadcrumb } from '../../app/crumbs';
import { InfoIcon } from '../../infopanel/InfoIcon';
import { useIsDesktop } from '../../app/useBreakpoint';
import MarkdownView from '../../scratchpad/MarkdownView';
import { useFeedbackShell, useFeedbackWired } from '../../feedback/FeedbackModule';
import { AskVoriButton } from '../../help/AskVoriButton';
import { detectPlatform } from '../../keys/chord';
import { listedActions } from '../../keys/registry';
import { PendingButton } from '../../components/PendingButton';
import { useSession } from '../../store/slices';
import { startTour } from '../../tours/EntryPoints';
import { useTour } from '../../tours/store';
import { HELP_ARTICLES, HELP_GROUPS, articleFor, filterArticles, type HelpArticle } from '../../help/help';
import { ICON } from '../../components/icons'
import { SearchField } from '../../components/Field';

export const blockAnchor = (id: string) => `help-${id}`;

const STRIP_ITEM = 'vori-tap-min flex items-center gap-xs rounded-sm border border-edge px-sm text-body text-fg-muted transition hover:bg-hover-soft hover:text-fg';

/** The Help menu strip (design §2): the same short list as the native
 *  Help menu, each a one-line action rather than an article. Take the tour
 *  runs the first-run tour through the tour engine's own door. Keyboard
 *  shortcuts goes to the live, registry-backed settings page — never a
 *  copied list — and is left off a phone, which has no keyboard. Report a
 *  bug opens the feedback module straight into the bug form, and only
 *  when the backend has wired feedback at all. */
function HelpStrip() {
  const isDesktop = useIsDesktop();
  const feedbackWired = useFeedbackWired();
  const openFeedback = useFeedbackShell((s) => s.setOpen);
  const hasShortcuts = isDesktop && listedActions(detectPlatform()).length > 0;
  // the tour engine's own rule (tours/EntryPoints.tsx): no slot from the
  // server means an engine without tours, so no door; none while one runs
  const tourKnown = useSession((s) => s.data.tour !== undefined);
  const touring = useTour((s) => s.run !== null);
  return (
    <nav aria-label="Help menu" className="flex flex-wrap gap-sm">
      {tourKnown && !touring && (
        <PendingButton type="button" onClick={() => startTour('first-run')} className={STRIP_ITEM}>
          <Compass size={ICON.inline} strokeWidth={1.5} /> Take the tour
        </PendingButton>
      )}
      {hasShortcuts && (
        <Link to="/settings/shortcuts" className={STRIP_ITEM}>
          <Keyboard size={ICON.inline} strokeWidth={1.5} /> Keyboard shortcuts
        </Link>
      )}
      {feedbackWired && (
        <button type="button" onClick={() => openFeedback(true, 'bug')} className={STRIP_ITEM}>
          <Bug size={ICON.inline} strokeWidth={1.5} /> Report a bug
        </button>
      )}
      <Link to="/settings/updates" className={STRIP_ITEM}>
        <ArrowDownToLine size={ICON.inline} strokeWidth={1.5} /> What's new
      </Link>
    </nav>
  );
}

function ArticleList({ current, query, setQuery }: {
  current?: string; query: string; setQuery: (q: string) => void;
}) {
  const shown = useMemo(() => new Set(filterArticles(query).map((a) => a.slug)), [query]);
  return (
    <div className="flex min-h-0 flex-col gap-md">
      <SearchField
        leading={<Search size={ICON.inline} strokeWidth={1.5} />}
        value={query}
        onChange={(e) => setQuery(e.target.value)}
        placeholder="filter the guide"
        aria-label="filter the guide"
      />
      {shown.size === 0 && <EmptyLine className="px-sm py-2xs">Nothing in the guide matches that</EmptyLine>}
      <nav aria-label="Guide articles" className="flex min-h-0 flex-col gap-md overflow-y-auto">
        {HELP_GROUPS.map((group) => {
          const articles = group.slugs.filter((s) => shown.has(s)).map((s) => articleFor(s)!);
          if (!articles.length) return null;
          return (
            <div key={group.id} className="flex flex-col">
              <div className="px-sm pb-2xs font-mono text-label uppercase text-fg-faint">{group.title}</div>
              {articles.map((a) => (
                <Link
                  key={a.slug}
                  to={`/help/${a.slug}`}
                  aria-current={a.slug === current ? 'page' : undefined}
                  className={`flex flex-col rounded-sm px-sm py-xs transition hover:bg-hover-soft ${a.slug === current ? 'bg-raised' : ''}`}
                  style={{ minHeight: 44 }}
                >
                  <span className="text-body text-fg">{a.title}</span>
                  <span className="text-body text-fg-muted">{a.summary}</span>
                </Link>
              ))}
            </div>
          );
        })}
      </nav>
    </div>
  );
}

function Article({ article }: { article: HelpArticle }) {
  const { hash } = useLocation();
  const top = useRef<HTMLElement>(null);
  const navigate = useNavigate();
  useEffect(() => {
    const target = hash ? document.getElementById(blockAnchor(hash.slice(1))) : null;
    if (target) target.scrollIntoView({ block: 'start' });
    else top.current?.scrollIntoView({ block: 'start' });
  }, [article.slug, hash]);
  return (
    <article ref={top} className="flex max-w-2xl flex-col gap-2xl" data-help-article={article.slug}>
      <PageHeader
        description={article.summary}
        actions={(
          /* No panel to close here, so a sent question goes Home, where
             the transcript and the answer are (design §6, point 4) */
          <AskVoriButton target={{ article: { slug: article.slug, title: article.title } }} onSent={() => navigate('/')} />
        )}
      >
        {article.title}
      </PageHeader>
      {article.blocks.map((block) => (
        <section key={block.id} id={blockAnchor(block.id)} className="flex scroll-mt-lg flex-col gap-md">
          <SectionHeader>{block.heading}</SectionHeader>
          <MarkdownView text={block.md} />
        </section>
      ))}
    </article>
  );
}

export default function HelpScreen() {
  const { slug } = useParams();
  const isDesktop = useIsDesktop();
  const [query, setQuery] = useState('');
  const article = articleFor(slug) ?? (isDesktop && !slug ? HELP_ARTICLES[0] : undefined);
  const unknown = Boolean(slug) && !articleFor(slug);

  return (
    <Page className="min-h-0">
      <div className="flex items-center gap-md empty:hidden">
        <Breadcrumb />
        <InfoIcon surface="help" />
      </div>
      <HelpStrip />
      <div className="flex min-h-0 flex-1 flex-col gap-2xl md:flex-row">
        {(isDesktop || !slug) && (
          <div className="flex min-h-0 w-full shrink-0 flex-col md:w-[300px]">
            <ArticleList current={article?.slug} query={query} setQuery={setQuery} />
          </div>
        )}
        {(isDesktop || slug) && (
          <div className="min-h-0 min-w-0 flex-1 overflow-y-auto pb-3xl">
            {unknown ? (
              <p className="text-body text-fg-muted">
                There is no guide article called “{slug}”. <Link to="/help" className="underline">See them all</Link>.
              </p>
            ) : article ? (
              <Article article={article} />
            ) : null}
          </div>
        )}
      </div>
    </Page>
  );
}
