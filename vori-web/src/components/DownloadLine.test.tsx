/**
 * onboarding 4.3 — the download line says the live slice, or nothing.
 */

import { describe, expect, it } from 'vitest';
import { bytes, downloadText, eta } from './DownloadLine';

describe('the model-download line', () => {
  it('says nothing when there is nothing to say', () => {
    expect(downloadText(undefined)).toBe('');           // an older backend
    expect(downloadText(null)).toBe('');
    expect(downloadText({})).toBe('');                  // a field at default
    expect(downloadText({ stage: 'idle' })).toBe('');
    expect(downloadText({ stage: 'ready', done: 10, total: 10 })).toBe('');
  });

  it('reads done, total and eta from the running download', () => {
    const text = downloadText({
      stage: 'downloading', done: 1_200_000_000, total: 2_300_000_000,
      eta_s: 240,
    });
    expect(text).toBe('downloading speech models · 1.2 GB of 2.3 GB · about 4 min');
  });

  it('drops the eta rather than guessing one', () => {
    expect(downloadText({ stage: 'downloading', done: 0, total: 8_300_000 }))
      .toBe('downloading speech models · 0 MB of 8 MB');
  });

  it('names a failure and says text still works', () => {
    const text = downloadText({ stage: 'error', error: 'no route to host' });
    expect(text).toContain('no route to host');
    expect(text).toContain('Text works');
  });

  it('formats sizes the way a person reads them', () => {
    expect(bytes(0)).toBe('0 MB');
    expect(bytes(-1)).toBe('0 MB');
    expect(bytes(8_300_000)).toBe('8 MB');
    expect(bytes(1_500_000_000)).toBe('1.5 GB');
  });

  it('describes a wait rather than measuring it', () => {
    expect(eta(0)).toBe('');
    expect(eta(12)).toBe('less than a minute');
    expect(eta(240)).toBe('about 4 min');
    expect(eta(7200)).toBe('about 2 h');
  });
});
