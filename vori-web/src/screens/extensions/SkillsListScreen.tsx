/**
 * `/extensions/skills` (skillsui, task 18) — the first Extensions area to
 * go live. The list *is* the index (design §3.2.4): name and use-when on
 * one line, badges only when true, a faint origin word on the right.
 * Sorted with the active project's own product first, then the skills
 * with no product (global), then the rest — reusing task 7's shared kit
 * throughout (`ExtensionList`/`ExtensionRow`/`EmptyState`), never a new
 * list or row.
 */
import { Page } from '../../components/Page';
import { BookOpen } from 'lucide-react';
import { useMemo } from 'react';
import { useNavigate } from 'react-router-dom';
import type { ExtensionRow as ExtensionRowData, ProjectsSlice } from 'vori-types';
import { InfoIcon } from '../../infopanel/InfoIcon';
import { ExtensionList } from '../../extensions/shared/ExtensionList';
import { ExtensionRow } from '../../extensions/shared/ExtensionRow';
import { EmptyState } from '../../components/EmptyState';
import { useExtensions, useProjects } from '../../store/slices';
import { INTENT } from './intent';
import { BRAND } from '../../brand';
import { Tag } from '../../components/Tag';
import { SayIt } from '../../extensions/shared/SayIt';
import { ICON } from '../../components/icons'

/** The active project's own product slug, or '' when there is none — the
 *  rank a row needs before "global" and "the rest" can be told apart. */
function activeProductSlug(projects: ProjectsSlice): string {
  if (!projects.active) return '';
  return projects.projects.find((p) => p.slug === projects.active)?.product ?? '';
}

/** `Ginu · found · project` (design §3.2.4): "found" wins outright — a row
 *  adopted from a repo is more informatively described by its provenance
 *  than by who it's scoped to; otherwise a row scoped to any product reads
 *  "project", and everything left (Ginu's own, unscoped) reads "vori". */
function originWord(row: ExtensionRowData): string {
  if (row.source?.kind === 'repo') return 'found';
  if (row.products.length > 0) return 'project';
  return BRAND.name;
}

/** The tail of an adopted skill's source url is `.../.claude/skills/<slug>`
 *  (skill_verbs.py's `adopt()`) — strip that back to the repo itself
 *  rather than showing the whole path in a chip. */
function repoLabel(url: string): string {
  const stripped = url.replace(/\/\.claude\/skills\/[^/]+\/?$/, '');
  const base = stripped.split('/').filter(Boolean).pop();
  return base || 'repo';
}

function sortSkills(rows: ExtensionRowData[], activeProduct: string): ExtensionRowData[] {
  const rank = (r: ExtensionRowData) => {
    if (activeProduct && r.products.includes(activeProduct)) return 0;
    if (r.products.length === 0) return 1;
    return 2;
  };
  return [...rows].sort((a, b) => rank(a) - rank(b) || a.name.localeCompare(b.name));
}

export function SkillsListScreen() {
  const rows = (useExtensions((s) => s.data.skills) ?? []) as ExtensionRowData[];
  const projects = useProjects((s) => s.data);
  const navigate = useNavigate();
  const activeProduct = activeProductSlug(projects);
  const sorted = useMemo(() => sortSkills(rows, activeProduct), [rows, activeProduct]);

  return (
    <Page scroll header={{ info: <InfoIcon surface="extensions-skills" />, description: <SayIt say={INTENT.skills.say} /> }}>

      <ExtensionList
        isEmpty={sorted.length === 0}
        emptyState={
          <EmptyState
            icon={<BookOpen size={ICON.nav} strokeWidth={1.5} />}
            message="no skills yet — a skill is how an agent gets a procedure right every time"
            sayItHint={INTENT.skills.say}
          />
        }
      >
        {sorted.map((row) => (
          <ExtensionRow
            key={row.slug}
            name={row.name}
            useWhen={row.use_when}
            products={row.products}
            modified={row.modified}
            updateAvailable={row.update_available}
            locked={row.system}
            enabled={row.enabled}
            onClick={() => navigate(`/extensions/skills/${row.slug}`)}
            badges={
              <>
                {row.source?.kind === 'repo' && typeof row.source.url === 'string' && (
                  <Tag verbatim>
                    in {repoLabel(row.source.url)}
                  </Tag>
                )}
                <span className="ml-auto font-mono text-label text-fg-faint">{originWord(row)}</span>
              </>
            }
          />
        ))}
      </ExtensionList>
    </Page>
  );
}
