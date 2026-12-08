/**
 * Create and edit an integration (B3, `integrationsdoor`) — **one modal for
 * both**, which is what design §6 asks for: *"the `+` opens the same modal
 * empty, with the kind picked first because it changes the rest of the
 * form"*. `slug === null` is the create; a slug is the edit, seeded from
 * `ext.read` so what you change is what is on disk rather than the
 * summary row the list happens to hold.
 *
 * Every save goes through `integration_verb` → `on_ext` →
 * `IntegrationVerbs`, the same call a spoken `ext integration create` makes.
 * There is no validation in this file and there must not be: a refusal is
 * whatever the store said, rendered verbatim in `ValidationRefusal`. The
 * one thing checked here is that the name is non-empty, and only to keep
 * the Save button honest — the server refuses a blank one too.
 *
 * The modal is not nested inside the detail modal: the list owns both and
 * swaps them, because a dialog inside a dialog gives two scrims, two
 * escape targets and an exit transition playing under an enter one.
 */
import { useEffect, useState } from 'react';
import { Button } from '../../components/Button';
import { Dialog } from '../../components/Dialog';
import { useServerQuery } from '../../connection/query';
import { ValidationRefusal } from '../shared/ValidationRefusal';
import {
  IntegrationForm, draftFromEnvelope, draftToFields, draftToPatch, emptyDraft,
  type IntegrationDraft,
} from './IntegrationForm';
import { integrationCreate, integrationEdit } from './integrationVerb';

interface ReadResult {
  envelope: Record<string, unknown>;
}

export function IntegrationEditModal({ slug, open, onClose, onCreated }: {
  /** null = create */
  slug: string | null;
  open: boolean;
  onClose: () => void;
  onCreated?: (slug: string) => void;
}) {
  const [draft, setDraft] = useState<IntegrationDraft>(emptyDraft);
  const [why, setWhy] = useState('');
  const [saving, setSaving] = useState(false);
  const read = useServerQuery<ReadResult>(
    'ext.read', { kind: 'integration', slug: slug ?? '' },
    { enabled: open && !!slug },
  );
  const envelope = read.data?.envelope;

  // Seed EXACTLY ONCE per opening, and only when there is something to
  // seed from. Both halves matter and both are load-bearing:
  //  - An edit whose `ext.read` has not landed — still in flight, or
  //    failed, or not served by this backend — must not fall back to an
  //    empty draft. Saving that would send a patch blanking every field of
  //    a definition the person only opened to rename.
  //  - Once seeded, a later refetch must not overwrite what is being
  //    typed. Any extensions patch invalidates every `ext.*` query
  //    (`connection/query.ts`), so a vault write anywhere — a trigger
  //    firing, another screen saving — would otherwise reset the form
  //    under the user's hands.
  const [seededFor, setSeededFor] = useState<string | null>(null);
  useEffect(() => {
    if (!open) {
      if (seededFor !== null) setSeededFor(null);
      return;
    }
    if (seededFor === (slug ?? '')) return;
    if (slug && !envelope) return;
    setWhy('');
    setDraft(slug ? draftFromEnvelope(envelope) : emptyDraft());
    setSeededFor(slug ?? '');
  }, [open, slug, envelope, seededFor]);

  const ready = open && seededFor === (slug ?? '');

  const save = async () => {
    if (!ready || !draft.name.trim() || saving) return;
    setSaving(true);
    const r = slug
      ? await integrationEdit(slug, draftToPatch(draft))
      : await integrationCreate(draftToFields(draft));
    setSaving(false);
    if (!r.ok) { setWhy(r.message); return; }
    const made = typeof r.item?.slug === 'string' ? r.item.slug : '';
    onClose();
    if (!slug && made && onCreated) onCreated(made);
  };

  return (
    <Dialog
      open={open}
      onClose={onClose}
      size="md"
      ariaLabel={slug ? `edit ${slug}` : 'new integration'}
      title={slug ? `Edit ${draft.name || slug}` : 'New integration'}
      footer={<>
        <span className="mr-auto text-label text-fg-faint">
          or say it — the spoken door runs the same checks
        </span>
        <Button variant="ghost" size="compact" onClick={onClose}>Cancel</Button>
        <Button pending={saving}
          variant="primary" size="compact" disabled={!ready || !draft.name.trim() || saving}
          onClick={save}
        >
          {slug ? 'Save' : 'Create'}
        </Button>
      </>}
    >
      {ready ? (
        <IntegrationForm draft={draft} onChange={setDraft} kindLocked={!!slug} />
      ) : (
        <p className="text-body text-fg-faint">
          {read.isError
            ? 'this definition could not be read, so there is nothing safe to '
              + 'edit against — nothing has been changed. Close this and try again.'
            : 'reading the definition…'}
        </p>
      )}
      <ValidationRefusal message={why} />
    </Dialog>
  );
}
