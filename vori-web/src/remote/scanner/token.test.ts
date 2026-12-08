/**
 * The scan → token rule (remote PWA §4.3). The cases that matter are the
 * ones a camera actually produces: the Mac's full URL, that URL with a
 * query or fragment tacked on, and everything that isn't ours.
 */
import { describe, expect, test } from 'vitest';
import { tokenFromScan } from './token';

const TOKEN = 'Fj3kd9_QqZ-abcDEF012345678901234';

describe('what the camera hands back', () => {
  test('the full URL the Mac encodes', () => {
    expect(tokenFromScan(`https://remote.ginu.ai/r/${TOKEN}`)).toBe(TOKEN);
  });

  test('a trailing slash', () => {
    expect(tokenFromScan(`https://remote.ginu.ai/r/${TOKEN}/`)).toBe(TOKEN);
  });

  test('a query string and a fragment', () => {
    expect(tokenFromScan(`https://remote.ginu.ai/r/${TOKEN}?utm_source=qr#top`)).toBe(TOKEN);
  });

  test('the dev harness query form', () => {
    expect(tokenFromScan(`http://192.168.1.10:5173/?t=${TOKEN}`)).toBe(TOKEN);
  });

  test('a bare token, no URL around it', () => {
    expect(tokenFromScan(TOKEN)).toBe(TOKEN);
  });

  test('surrounding whitespace is not a reason to refuse', () => {
    expect(tokenFromScan(`  https://remote.ginu.ai/r/${TOKEN}\n`)).toBe(TOKEN);
  });
});

describe('what it refuses', () => {
  test('garbage', () => {
    expect(tokenFromScan('WIFI:S:cafe;T:WPA;P:hunter2;;')).toBeNull();
    expect(tokenFromScan('just some words')).toBeNull();
    expect(tokenFromScan('')).toBeNull();
    expect(tokenFromScan('   ')).toBeNull();
  });

  test('a URL with no token in it — including our own landing page', () => {
    expect(tokenFromScan('https://remote.ginu.ai/r')).toBeNull();
    expect(tokenFromScan('https://remote.ginu.ai/r/')).toBeNull();
    expect(tokenFromScan('https://example.com/')).toBeNull();
  });

  test('a path that looks like ours but goes deeper', () => {
    expect(tokenFromScan(`https://remote.ginu.ai/r/${TOKEN}/extra`)).toBeNull();
  });

  test('a token with characters no token has', () => {
    expect(tokenFromScan('https://remote.ginu.ai/r/not%20a%20token')).toBeNull();
    expect(tokenFromScan('../../etc/passwd')).toBeNull();
  });
});
