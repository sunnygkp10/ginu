/**
 * The integration definition form (B3, `integrationsdoor`) — the fields of
 * `extensions/integrations/<slug>.yaml` (design §3.3, `vori/extensions/
 * integrations.py`), and nothing else. It renders the fields; the modal
 * around it owns the buttons, the save and the refusal, so create and edit
 * are one form and not two that drift.
 *
 * **The kind is picked first because it changes the rest of the form**
 * (design §6). An `mcp` integration is a server Ginu hands to Claude Code:
 * transport, command or url, and how a credential reaches it. A `command`
 * integration is a check and a fix: the probe that answers *am I still
 * signed in?* and the repair that makes it true again. An `mcp` probe and
 * repair are implicit — an `initialize` handshake and a restart — so this
 * form does not offer them, exactly as the store refuses them.
 *
 * On edit the kind is shown and not editable: `update_integration` refuses
 * a change of it, on the grounds that an MCP server and a shell command
 * share nothing but a name, and a form that offered the change would be
 * offering a refusal.
 *
 * ## Credentials are SLOTS here
 *
 * The `secrets` rows declare `{key, env_var, required, hint}` — that a
 * credential exists, what environment variable it fills, and where to get
 * one. **There is no value field on this form and there must never be
 * one.** A value is pasted into the detail modal's own field, which goes
 * to the keychain through a different call entirely; this form's payload
 * travels through `integration_verb`, which refuses a value under every
 * spelling whichever door it came from.
 */
import type { ReactNode } from 'react';
import { Dropdown } from '../../components/Dropdown';
import { TextArea, TextField } from '../../components/Field';
import { RadioGroup } from '../shared/RadioGroup';
import { Card } from '../../components/Card';

export type IntegrationKind = 'mcp' | 'command';
export type Transport = 'stdio' | 'http' | 'sse';

export interface SecretSlot {
  key: string;
  env_var: string;
  required: boolean;
  hint: string;
}

/** One `mcp.env` or `mcp.headers` row. `secret` names a declared slot;
 *  `value` is a literal, and only `env` may carry one — a header exists
 *  here to carry an authorization token, so it has no literal form. */
export interface WiringRow {
  name: string;
  fromSecret: boolean;
  secret: string;
  value: string;
}

export interface IntegrationDraft {
  name: string;
  use_when: string;
  kind: IntegrationKind;
  transport: Transport;
  command: string;
  args: string;
  url: string;
  server_name: string;
  env: WiringRow[];
  headers: WiringRow[];
  probeRun: string;
  probeTimeout: string;
  probeExpectExit: string;
  probeOkWhen: string;
  repairRun: string;
  repairTimeout: string;
  repairInteractive: boolean;
  repairUnattended: boolean;
  secrets: SecretSlot[];
  notes: string;
}

export function emptyDraft(): IntegrationDraft {
  return {
    name: '', use_when: '', kind: 'mcp',
    transport: 'stdio', command: '', args: '', url: '', server_name: '',
    env: [], headers: [],
    probeRun: '', probeTimeout: '', probeExpectExit: '', probeOkWhen: '',
    repairRun: '', repairTimeout: '',
    repairInteractive: false, repairUnattended: false,
    secrets: [], notes: '',
  };
}

function str(v: unknown): string {
  return typeof v === 'string' ? v : v === undefined || v === null ? '' : String(v);
}

function wiringRows(v: unknown): WiringRow[] {
  if (!Array.isArray(v)) return [];
  return v.map((raw) => {
    const e = (raw ?? {}) as Record<string, unknown>;
    return {
      name: str(e.name),
      fromSecret: typeof e.secret === 'string' && e.secret !== '',
      secret: str(e.secret),
      value: str(e.value),
    };
  });
}

/** An `ext.read` envelope → a draft. Every field is read with a default:
 *  the frontend must tolerate an older backend, and an integration written
 *  by hand may be missing anything. */
export function draftFromEnvelope(env: Record<string, unknown> | undefined): IntegrationDraft {
  const d = emptyDraft();
  if (!env) return d;
  const mcp = (env.mcp ?? {}) as Record<string, unknown>;
  const probe = (env.probe ?? {}) as Record<string, unknown>;
  const repair = (env.repair ?? {}) as Record<string, unknown>;
  const kind = env.integration_kind === 'command' ? 'command' : 'mcp';
  return {
    ...d,
    name: str(env.name),
    use_when: str(env.use_when),
    kind,
    transport: (['stdio', 'http', 'sse'].includes(str(mcp.transport))
      ? str(mcp.transport) : 'stdio') as Transport,
    command: str(mcp.command),
    args: Array.isArray(mcp.args) ? (mcp.args as unknown[]).map(str).join(' ') : '',
    url: str(mcp.url),
    server_name: str(mcp.server_name),
    env: wiringRows(mcp.env),
    headers: wiringRows(mcp.headers),
    probeRun: str(probe.run),
    probeTimeout: probe.timeout_s === undefined ? '' : str(probe.timeout_s),
    probeExpectExit: probe.expect_exit === undefined ? '' : str(probe.expect_exit),
    probeOkWhen: str(probe.ok_when),
    repairRun: str(repair.run),
    repairTimeout: repair.timeout_s === undefined ? '' : str(repair.timeout_s),
    repairInteractive: repair.interactive === true,
    repairUnattended: repair.unattended === true,
    secrets: Array.isArray(env.secrets)
      ? (env.secrets as unknown[]).map((raw) => {
        const s = (raw ?? {}) as Record<string, unknown>;
        return {
          key: str(s.key), env_var: str(s.env_var),
          required: s.required !== false, hint: str(s.hint),
        };
      })
      : [],
    notes: str(env.notes),
  };
}

function wiringOut(rows: WiringRow[], allowValue: boolean): Record<string, unknown>[] {
  return rows
    .filter((r) => r.name.trim())
    .map((r) => (r.fromSecret || !allowValue
      ? { name: r.name.trim(), secret: r.secret.trim() }
      : { name: r.name.trim(), value: r.value }));
}

function num(v: string): number | undefined {
  const t = v.trim();
  if (!t) return undefined;
  const n = Number(t);
  return Number.isInteger(n) ? n : undefined;
}

/** The draft as `on_ext` wants it. `undefined` values are dropped so an
 *  untouched optional field falls back to the store's own default rather
 *  than being written as an empty one. */
export function draftToFields(d: IntegrationDraft): Record<string, unknown> {
  const out: Record<string, unknown> = {
    name: d.name.trim(),
    use_when: d.use_when.trim(),
    integration_kind: d.kind,
    secrets: d.secrets
      .filter((s) => s.key.trim())
      .map((s) => ({
        key: s.key.trim(), env_var: s.env_var.trim(),
        required: s.required, hint: s.hint.trim(),
      })),
    notes: d.notes,
  };
  if (d.kind === 'mcp') {
    const mcp: Record<string, unknown> = { transport: d.transport, scope: 'user' };
    if (d.transport === 'stdio') {
      mcp.command = d.command.trim();
      const args = d.args.trim().split(/\s+/).filter(Boolean);
      if (args.length) mcp.args = args;
    } else {
      mcp.url = d.url.trim();
    }
    if (d.server_name.trim()) mcp.server_name = d.server_name.trim();
    if (d.env.length) mcp.env = wiringOut(d.env, true);
    if (d.headers.length) mcp.headers = wiringOut(d.headers, false);
    out.mcp = mcp;
  } else {
    const probe: Record<string, unknown> = { run: d.probeRun.trim() };
    const pt = num(d.probeTimeout);
    if (pt !== undefined) probe.timeout_s = pt;
    const px = num(d.probeExpectExit);
    if (px !== undefined) probe.expect_exit = px;
    if (d.probeOkWhen.trim()) probe.ok_when = d.probeOkWhen.trim();
    out.probe = probe;

    const repair: Record<string, unknown> = { run: d.repairRun.trim() };
    const rt = num(d.repairTimeout);
    if (rt !== undefined) repair.timeout_s = rt;
    repair.interactive = d.repairInteractive;
    // The store forces this to false when `interactive` is set, in the
    // file rather than at read time. Mirror it here so the form never
    // shows a state the saved definition would not have.
    repair.unattended = d.repairInteractive ? false : d.repairUnattended;
    out.repair = repair;
  }
  return out;
}

/** An edit's patch: the same shape minus `integration_kind`, which the
 *  store refuses to change in place. */
export function draftToPatch(d: IntegrationDraft): Record<string, unknown> {
  const { integration_kind: _kind, ...rest } = draftToFields(d);
  void _kind;
  return rest;
}

function Row({ label, hint, children }: {
  label: string; hint?: string; children: ReactNode;
}) {
  return (
    <label className="flex flex-col gap-2xs">
      <span className="font-mono text-label uppercase text-fg-faint">{label}</span>
      {children}
      {hint && <span className="text-label text-fg-faint">{hint}</span>}
    </label>
  );
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="flex flex-col gap-md">
      <span className="font-mono text-label font-semibold uppercase text-fg-faint">{title}</span>
      {children}
    </div>
  );
}

function Check({ label, checked, onChange, disabled, note }: {
  label: string; checked: boolean; onChange: (v: boolean) => void;
  disabled?: boolean; note?: string;
}) {
  return (
    <label className="flex items-start gap-sm">
      <input
        type="checkbox" checked={checked} disabled={disabled}
        onChange={(e) => onChange(e.target.checked)}
        className="mt-2xs shrink-0"
      />
      <span className="flex flex-col gap-3xs">
        <span className="text-body text-fg">{label}</span>
        {note && <span className="text-label text-fg-faint">{note}</span>}
      </span>
    </label>
  );
}

function WiringRows({ title, rows, onChange, allowValue, slots, addLabel, note }: {
  title: string;
  rows: WiringRow[];
  onChange: (next: WiringRow[]) => void;
  allowValue: boolean;
  slots: string[];
  addLabel: string;
  note: string;
}) {
  const set = (i: number, patch: Partial<WiringRow>) =>
    onChange(rows.map((r, j) => (j === i ? { ...r, ...patch } : r)));
  return (
    <Section title={title}>
      <span className="text-label text-fg-faint">{note}</span>
      {rows.map((r, i) => (
        <div key={i} className="flex flex-wrap items-center gap-sm">
          <TextField
            value={r.name} onChange={(e) => set(i, { name: e.target.value })}
            placeholder="name" aria-label={`${title} name ${i + 1}`}
            className="w-32 flex-none"
          />
          {allowValue && (
            <Dropdown
              value={r.fromSecret ? 'secret' : 'value'} aria-label={`${title} source ${i + 1}`}
              onChange={(next) => set(i, { fromSecret: next === 'secret' })}
              className="w-28 flex-none"
              options={[{ value: 'secret', label: 'from slot' }, { value: 'value', label: 'literal' }]}
            />
          )}
          {r.fromSecret || !allowValue ? (
            <Dropdown
              value={r.secret} onChange={(next) => set(i, { secret: next })}
              aria-label={`${title} slot ${i + 1}`} className="min-w-0 flex-1"
              options={[{ value: '', label: '— pick a declared slot —' }, ...slots.map((s) => ({ value: s, label: s }))]}
            />
          ) : (
            <TextField
              value={r.value} onChange={(e) => set(i, { value: e.target.value })}
              placeholder="a literal — never a credential"
              aria-label={`${title} value ${i + 1}`} className="min-w-0 flex-1"
            />
          )}
          <button
            type="button" onClick={() => onChange(rows.filter((_, j) => j !== i))}
            aria-label={`remove ${title} row ${i + 1}`}
            className="rounded-sm border border-line px-sm py-xs text-body text-fg-faint transition-colors duration-swap hover:text-fg"
          >
            ×
          </button>
        </div>
      ))}
      <button
        type="button"
        onClick={() => onChange([...rows, { name: '', fromSecret: true, secret: '', value: '' }])}
        className="self-start rounded-sm border border-line px-sm py-2xs text-body text-fg-muted transition-colors duration-swap hover:text-fg"
      >
        {addLabel}
      </button>
    </Section>
  );
}

export function IntegrationForm({ draft, onChange, kindLocked }: {
  draft: IntegrationDraft;
  onChange: (next: IntegrationDraft) => void;
  /** true on an edit: the store refuses a kind change in place */
  kindLocked: boolean;
}) {
  const set = (patch: Partial<IntegrationDraft>) => onChange({ ...draft, ...patch });
  const slots = draft.secrets.map((s) => s.key.trim()).filter(Boolean);

  const setSecret = (i: number, patch: Partial<SecretSlot>) =>
    set({ secrets: draft.secrets.map((s, j) => (j === i ? { ...s, ...patch } : s)) });

  return (
    <div className="flex flex-col gap-xl">
      <Section title="what it is">
        <Row label="name" hint="what Ginu will call it; the slug comes from this">
          <TextField
            autoFocus={!kindLocked} value={draft.name}
            onChange={(e) => set({ name: e.target.value })}
            placeholder="Linear"
          />
        </Row>
        <Row label="use when" hint="one line — this is what Ginu reads to decide it can reach this">
          <TextField
            value={draft.use_when}
            onChange={(e) => set({ use_when: e.target.value })}
            placeholder="issues, cycles, triage"
          />
        </Row>
      </Section>

      <Section title="kind">
        {kindLocked ? (
          <p className="text-body text-fg-faint">
            <span className="font-mono text-fg">{draft.kind}</span> — the kind is fixed
            once created. An MCP server and a shell command share nothing but a name, so
            changing it in place would leave a definition half describing each. Make the
            other one and delete this.
          </p>
        ) : (
          <RadioGroup
            name="integration kind"
            value={draft.kind}
            onChange={(v) => set({ kind: v })}
            options={[
              {
                value: 'mcp', label: 'MCP server',
                note: 'gives your agents tools to call. Ginu keeps Claude Code’s '
                  + 'user-scope list matching this one. Its probe is an initialize '
                  + 'handshake and its repair is a restart — both built in.',
              },
              {
                value: 'command', label: 'command',
                note: 'anything else with a check and a fix — a cloud login, say. '
                  + 'You write the probe that answers “am I still signed in?” '
                  + 'and, if there is one, the repair.',
              },
            ]}
          />
        )}
      </Section>

      {draft.kind === 'mcp' ? (
        <>
          <Section title="how it is reached">
            <RadioGroup
              name="transport"
              value={draft.transport}
              onChange={(v) => set({ transport: v })}
              options={[
                { value: 'stdio', label: 'stdio', note: 'spawned as a process, per worker' },
                { value: 'http', label: 'http', note: 'fetched from a URL' },
                { value: 'sse', label: 'sse', note: 'fetched from a URL, streaming' },
              ]}
            />
            {draft.transport === 'stdio' ? (
              <>
                <Row label="command">
                  <TextField
                    value={draft.command} placeholder="npx"
                    onChange={(e) => set({ command: e.target.value })}
                  />
                </Row>
                <Row label="args" hint="space separated">
                  <TextField
                    value={draft.args}
                    placeholder="-y @acme/mcp-server"
                    onChange={(e) => set({ args: e.target.value })}
                  />
                </Row>
              </>
            ) : (
              <Row label="url">
                <TextField
                  value={draft.url} placeholder="https://…"
                  onChange={(e) => set({ url: e.target.value })}
                />
              </Row>
            )}
            <Row label="server name"
                 hint="optional — the name Claude Code knows it by; the slug is used when blank">
              <TextField
                value={draft.server_name}
                onChange={(e) => set({ server_name: e.target.value })}
              />
            </Row>
            <p className="text-label text-fg-faint">
              scope is always <span className="font-mono">user</span> — Ginu never writes
              into a repo.
            </p>
          </Section>

          <WiringRows
            title="environment"
            rows={draft.env} onChange={(env) => set({ env })}
            allowValue slots={slots} addLabel="+ environment variable"
            note="what the server is spawned with. A slot is filled from the keychain at
                  spawn; a literal is written into the definition, so it must not be a
                  credential — the vault refuses one that looks like a token."
          />
          <WiringRows
            title="headers"
            rows={draft.headers} onChange={(headers) => set({ headers })}
            allowValue={false} slots={slots} addLabel="+ header"
            note="a header names a declared slot and never carries a literal — carrying an
                  authorization token is the whole reason one is here."
          />
        </>
      ) : (
        <>
          <Section title="probe — is it alive?">
            <Row label="run" hint="the command that answers “am I still signed in?”">
              <TextField
                value={draft.probeRun}
                placeholder="cloudtool whoami"
                onChange={(e) => set({ probeRun: e.target.value })}
              />
            </Row>
            <div className="flex flex-wrap gap-md">
              <div className="w-28">
                <Row label="timeout s"><TextField
                  value={draft.probeTimeout} placeholder="20" inputMode="numeric"
                  onChange={(e) => set({ probeTimeout: e.target.value })}
                /></Row>
              </div>
              <div className="w-28">
                <Row label="expect exit"><TextField
                  value={draft.probeExpectExit} placeholder="0" inputMode="numeric"
                  onChange={(e) => set({ probeExpectExit: e.target.value })}
                /></Row>
              </div>
              <div className="min-w-0 flex-1">
                <Row label="ok when" hint="optional — text that must appear in stdout">
                  <TextField
                    value={draft.probeOkWhen}
                    onChange={(e) => set({ probeOkWhen: e.target.value })}
                  />
                </Row>
              </div>
            </div>
          </Section>

          <Section title="repair — make it true again">
            <Row label="run" hint="leave blank if there is no repair">
              <TextField
                value={draft.repairRun}
                placeholder="cloudtool login --profile dev"
                onChange={(e) => set({ repairRun: e.target.value })}
              />
            </Row>
            <div className="w-28">
              <Row label="timeout s"><TextField
                value={draft.repairTimeout} placeholder="300" inputMode="numeric"
                onChange={(e) => set({ repairTimeout: e.target.value })}
              /></Row>
            </div>
            <Check
              label="needs a person" checked={draft.repairInteractive}
              onChange={(v) => set({ repairInteractive: v })}
              note="it opens a browser tab and waits — Ginu never claims success on a login it cannot see"
            />
            <Check
              label="may run unattended" checked={draft.repairInteractive ? false : draft.repairUnattended}
              disabled={draft.repairInteractive}
              onChange={(v) => set({ repairUnattended: v })}
              note={draft.repairInteractive
                ? 'off, and not yours to set: a repair that needs a person cannot also run at 3am'
                : 'a trigger marked act-now may run this while nobody is watching'}
            />
          </Section>
        </>
      )}

      <Section title="credentials">
        <span className="text-label text-fg-faint">
          Declare the slots — that a credential exists, and which environment variable it
          fills. <span className="text-fg">No value is typed here or accepted by voice.</span>{' '}
          Paste one into the integration&rsquo;s own detail view once it is saved.
        </span>
        {draft.secrets.map((s, i) => (
          <Card key={i} className="flex flex-col gap-sm">
            <div className="flex flex-wrap items-center gap-sm">
              <TextField
                value={s.key} onChange={(e) => setSecret(i, { key: e.target.value })}
                placeholder="key" aria-label={`credential key ${i + 1}`}
                className="min-w-0 flex-1 basis-24" mono
              />
              <TextField
                value={s.env_var} onChange={(e) => setSecret(i, { env_var: e.target.value })}
                placeholder="ENV_VAR" aria-label={`credential env var ${i + 1}`}
                className="min-w-0 flex-1 basis-28" mono
              />
              <Check
                label="required" checked={s.required}
                onChange={(v) => setSecret(i, { required: v })}
              />
              <span className="flex-1" />
              <button
                type="button" aria-label={`remove credential ${i + 1}`}
                onClick={() => set({ secrets: draft.secrets.filter((_, j) => j !== i) })}
                className="rounded-sm border border-line px-sm py-xs text-body text-fg-faint transition-colors duration-swap hover:text-fg"
              >
                ×
              </button>
            </div>
            <TextField
              value={s.hint} onChange={(e) => setSecret(i, { hint: e.target.value })}
              placeholder="hint — one line, where to get one"
              aria-label={`credential hint ${i + 1}`}
            />
          </Card>
        ))}
        <button
          type="button"
          onClick={() => set({
            secrets: [...draft.secrets, { key: '', env_var: '', required: true, hint: '' }],
          })}
          className="self-start rounded-sm border border-line px-sm py-2xs text-body text-fg-muted transition-colors duration-swap hover:text-fg"
        >
          + credential slot
        </button>
      </Section>

      <Section title="notes">
        <TextArea
          value={draft.notes} onChange={(e) => set({ notes: e.target.value })}
          rows={3} aria-label="notes"
          placeholder="how to get access — the procedure, never the credential"
         
        />
      </Section>
    </div>
  );
}
