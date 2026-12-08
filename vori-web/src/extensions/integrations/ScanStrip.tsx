/**
 * The scan strip above the integrations list (task 28 `integrationui`):
 * shown only when a foreign-config find exists (task 27 `claude_mcp`'s
 * `scan_foreign()` — Cursor, Windsurf, Claude Desktop, an in-repo
 * `.mcp.json`) — never a permanently visible empty strip, per the design's
 * "list foreign-config finds, adopt only on explicit say-so" rule.
 *
 * No live query serves a scan result to the browser yet — `claude_mcp.py`
 * never registered a `view()`/façade contribution, and nothing wires
 * `scan_foreign()` onto a `reg.query` a screen can call — so `useServerQuery`
 * stays unserved and this renders nothing today, honestly, rather than a
 * fabricated empty or populated strip. The shape below is ready the moment
 * a later task adds that query under this name.
 */
import { useServerQuery } from '../../connection/query';

interface ForeignFind {
  name: string;
  where: string;
  [k: string]: unknown;
}

export function ScanStrip() {
  const scan = useServerQuery<ForeignFind[]>('ext.integration_scan_foreign', {});
  const finds = scan.data ?? [];
  if (finds.length === 0) return null;

  return (
    <div className="flex flex-col gap-sm rounded-md border border-dashed border-line bg-raised px-lg py-sm">
      <span className="font-mono text-body text-fg-muted">
        found {finds.length} server{finds.length === 1 ? '' : 's'} outside Ginu — adopt one on your
        say-so, never automatically
      </span>
      <div className="flex flex-col gap-2xs">
        {finds.map((f) => (
          <div key={f.name} className="flex items-center gap-sm font-mono text-body text-fg-faint">
            <span className="min-w-0 flex-1 truncate">{f.name}</span>
            <span className="text-label">{f.where}</span>
          </div>
        ))}
      </div>
    </div>
  );
}
