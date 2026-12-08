import { describe, expect, test } from 'vitest';
import type { ShellRow } from 'vori-types';
import { isBusy, shellGlyph, shellState } from './shellState';

const row = (rest: Partial<ShellRow> = {}): ShellRow => ({ id: 'a', name: 'a', group: '', cwd: '/w', cmd: 'zsh', status: 'running', attached_by: [], activity_at: 0, last_input_at: 0, cols: 80, rows: 24, sort_key: 0, ...rest });

describe('shellGlyph', () => {
  test('maps every state to its shape', () => {
    expect(shellGlyph(row({ state: 'running', busy: false }))).toBe('idle');
    expect(shellGlyph(row({ state: 'running', busy: true }))).toBe('running');
    expect(shellGlyph(row({ state: 'running', busy: true, attention: true }))).toBe('blocked');
    expect(shellGlyph(row({ state: 'running', busy: false, attention: true }))).toBe('blocked');
    expect(shellGlyph(row({ state: 'stopped', status: 'dead', exit_code: 0 }))).toBe('stopped');
    expect(shellGlyph(row({ state: 'stopped', status: 'dead', exit_code: 3 }))).toBe('failed');
  });
  test('an older backend is read from status and cmd', () => {
    expect(shellState(row({ status: 'dead' }))).toBe('stopped');
    expect(shellGlyph(row({ status: 'dead' }))).toBe('stopped');
    expect(shellGlyph(row({ cmd: 'zsh' }))).toBe('idle');
    expect(shellGlyph(row({ cmd: 'npm' }))).toBe('running');
  });
  test('a stopped shell is never busy or attention-flagged, even if the fields linger', () => {
    expect(isBusy(row({ state: 'stopped', status: 'dead', busy: true, cmd: 'npm' }))).toBe(false);
    expect(shellGlyph(row({ state: 'stopped', status: 'dead', busy: true, attention: true }))).toBe('stopped');
  });
  test('the host\'s busy flag outranks the command guess', () => {
    expect(isBusy(row({ cmd: 'npm', busy: false }))).toBe(false);
  });
});
