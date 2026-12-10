/**
 * Where a page's HTML comes from (htmlpad design §10.4).
 *
 * A desktop tab on this machine fetches `GET /page/<id>/<version>`, served
 * as text by the state server. Everything else — the phone, a tab pointed
 * at another machine, the Tauri window — asks the query channel the way
 * scratchpad images do (`imageSource.ts`'s `viaQuery`), and the reply is
 * the fragment in numbered chunks so the relay can split it.
 *
 * A stored version never changes, so a fetched fragment is cached by
 * `id@version` for the life of the tab.
 */

import { connection } from '../connection/connection';
import { withKey } from '../connection/launchKey';
import { viaQuery } from '../scratchpad/imageSource';

const CACHE_MAX = 8;
const cache = new Map<string, string>();
const inflight = new Map<string, Promise<string>>();

// `p[-]`, not `p-`: the spacing lint reads `p-[…]` as a padding utility
const ID = /^p[-][0-9a-f]{8}$/;

function remember(key: string, html: string): string {
  cache.set(key, html);
  if (cache.size > CACHE_MAX) cache.delete(cache.keys().next().value as string);
  return html;
}

async function overHttp(id: string, version: number): Promise<string> {
  const r = await fetch(withKey(`/page/${id}/${version}`));
  if (!r.ok) throw new Error(`page fetch: ${r.status}`);
  return r.text();
}

/** The reply is `{n, "0": …, "1": …}` — each chunk its own key, so the
 *  relay can split the reply by key (vori/pages/serve.py). */
async function overQuery(id: string, version: number): Promise<string> {
  const r = await connection.query<Record<string, unknown>>('page.html', { id, version });
  const n = typeof r.n === 'number' ? r.n : -1;
  if (n < 1) throw new Error('page fetch: no chunks');
  const parts: string[] = [];
  for (let i = 0; i < n; i++) {
    const part = r[String(i)];
    if (typeof part !== 'string') throw new Error('page fetch: a chunk is missing');
    parts.push(part);
  }
  return parts.join('');
}

/** The fragment for one stored page version. Rejects for a malformed id
 *  before anything is asked. */
export function fetchPage(id: string, version: number): Promise<string> {
  if (!ID.test(id) || !Number.isInteger(version) || version < 1) {
    return Promise.reject(new Error('page fetch: bad id'));
  }
  const key = `${id}@${version}`;
  const hit = cache.get(key);
  if (hit !== undefined) return Promise.resolve(hit);
  let p = inflight.get(key);
  if (!p) {
    p = (viaQuery() ? overQuery(id, version) : overHttp(id, version))
      .then((html) => remember(key, html))
      .finally(() => inflight.delete(key));
    inflight.set(key, p);
  }
  return p;
}

/** For tests: forget every cached fragment. */
export function clearPageCache(): void {
  cache.clear();
  inflight.clear();
}
