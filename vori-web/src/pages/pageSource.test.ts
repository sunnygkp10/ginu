/**
 * htmlpad task 1.7 — where a page's HTML comes from: the desk route over
 * HTTP, or the chunked `page.html` query for the phone, reassembled in order.
 */

import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';

let remote = false;
const replies: Record<string, unknown>[] = [];
const asked: Array<[string, Record<string, unknown>]> = [];

vi.mock('../scratchpad/imageSource', () => ({ viaQuery: () => remote }));
vi.mock('../connection/connection', () => ({
  connection: {
    query: (name: string, params: Record<string, unknown>) => {
      asked.push([name, params]);
      return Promise.resolve(replies.shift());
    },
  },
}));

import { clearPageCache, fetchPage } from './pageSource';

beforeEach(() => {
  clearPageCache();
  asked.length = 0;
  replies.length = 0;
});
afterEach(() => vi.unstubAllGlobals());

describe('fetchPage', () => {
  test('desk: GET /page/<id>/<version>', async () => {
    remote = false;
    const fetchMock = vi.fn(async (_url: string) => new Response('<article></article>'));
    vi.stubGlobal('fetch', fetchMock);
    await expect(fetchPage('p-0123abcd', 1)).resolves.toBe('<article></article>');
    expect(fetchMock).toHaveBeenCalledWith('/page/p-0123abcd/1');
  });

  test('desk: a 404 rejects', async () => {
    remote = false;
    vi.stubGlobal('fetch', async () => new Response('', { status: 404 }));
    await expect(fetchPage('p-0123abcd', 2)).rejects.toThrow();
  });

  test('phone: chunks reassembled in order, cached by version', async () => {
    remote = true;
    replies.push({ n: 3, 2: 'c', 0: 'a', 1: 'b' });
    await expect(fetchPage('p-0123abcd', 1)).resolves.toBe('abc');
    expect(asked).toEqual([['page.html', { id: 'p-0123abcd', version: 1 }]]);
    await expect(fetchPage('p-0123abcd', 1)).resolves.toBe('abc');
    expect(asked).toHaveLength(1);
  });

  test('phone: a missing chunk rejects rather than showing half a page', async () => {
    remote = true;
    replies.push({ n: 3, 0: 'a', 2: 'c' });
    await expect(fetchPage('p-0123abcd', 1)).rejects.toThrow(/chunk/);
  });

  test('a malformed id is refused before anything is asked', async () => {
    remote = true;
    for (const bad of ['../x', 'p-zz', 'P-0123ABCD', '']) {
      await expect(fetchPage(bad, 1)).rejects.toThrow(/bad id/);
    }
    await expect(fetchPage('p-0123abcd', 0)).rejects.toThrow(/bad id/);
    expect(asked).toHaveLength(0);
  });
});
