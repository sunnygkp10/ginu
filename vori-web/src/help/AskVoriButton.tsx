/**
 * Ask vori (in-app help design §6): hands a question about one info panel
 * or one help article to the one main conversation — there is no second
 * chat box. The visible words read like a person typed them (the phrase
 * table for a panel, the article's title for an article); the surface or
 * article id rides beside them as a structured `help` field on the `say`
 * act (decision 7), so it never shows in the transcript and typing cannot
 * forge it. The session turns it into the turn marker's `help:` facet and
 * the brain looks it up with `taskctl help`.
 *
 * It spins while the send is in flight and cannot double-send; it is
 * disabled, with the reason, while the session is not connected. `onSent`
 * runs once the session has the turn — the info panel closes (decision 5),
 * the help page goes Home, where the answer appears.
 */

import { connection } from '../connection/connection';
import { PendingButton } from '../components/PendingButton';
import { askPhrases } from '../infopanel/askPhrases';
import type { InfoSurface } from '../infopanel/content';
import { useLive } from '../store/live';
import { usePendingSay } from '../store/pendingSay';
import meta from './help.meta.generated.json';

export type AskTarget =
  | { surface: InfoSurface }
  | { article: { slug: string; title: string; block?: string } };

export function askText(target: AskTarget): string {
  if ('surface' in target) return askPhrases()[target.surface];
  const title = target.article.title;
  return `Can you walk me through ${title.charAt(0).toLowerCase()}${title.slice(1)}?`;
}

export function askHelpField(target: AskTarget): { surface: string } | { article: string; block?: string } {
  if ('surface' in target) return { surface: target.surface };
  const { slug, block } = target.article;
  return block ? { article: slug, block } : { article: slug };
}

export function AskVoriButton({ target, onSent, className = '' }: {
  target: AskTarget; onSent?: () => void; className?: string;
}) {
  const live = useLive((s) => s.conn === 'live');
  const send = () => new Promise<void>((resolve, reject) => {
    const text = askText(target);
    const rid = connection.act('say', { text, help: askHelpField(target) }, (ok, why) => {
      if (!ok) {
        usePendingSay.getState().fail(rid, why);
        reject(new Error(why || 'The question could not be sent.'));
        return;
      }
      resolve();
      onSent?.();
    });
    usePendingSay.getState().start(rid, text);
  });
  return (
    <PendingButton
      type="button"
      onClick={send}
      disabled={!live}
      title={live ? `Ask ${meta.name} about this in the conversation` : 'Not connected to the session'}
      className={`vori-tap-min flex shrink-0 items-center gap-xs rounded-sm border border-line px-sm text-label text-fg-muted transition hover:bg-hover hover:text-fg disabled:cursor-not-allowed disabled:opacity-50 ${className}`}
    >
      <span aria-hidden="true" className="font-mono font-semibold">◉‿◉</span>
      Ask {meta.name}
    </PendingButton>
  );
}
