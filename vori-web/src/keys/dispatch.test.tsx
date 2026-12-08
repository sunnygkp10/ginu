import { act, render } from '@testing-library/react';
import { useState } from 'react';
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { createDispatcher, dispatcher, domScopes, installDispatcher } from './dispatch';
import { useAction } from './useAction';

const MOD_M = { code: 'KeyM', metaKey: true, shiftKey: true };
const press = (el: Element | Document, init: KeyboardEventInit) => {
  const ev = new KeyboardEvent('keydown', { bubbles: true, cancelable: true, ...init });
  el.dispatchEvent(ev);
  return ev;
};

/** A dispatcher on its own, fed by one listener on `document`, like the real one. */
function rig() {
  const d = createDispatcher('mac');
  const listener = (e: Event) => { d.handle(e as KeyboardEvent); };
  document.addEventListener('keydown', listener, true);
  return { d, off: () => document.removeEventListener('keydown', listener, true) };
}

let off = () => {};
beforeEach(() => { document.body.innerHTML = ''; });
afterEach(() => off());

describe('scope resolution', () => {
  test('domScopes lists data-key-scope ancestors nearest first, then app and global', () => {
    document.body.innerHTML = '<div data-key-scope="overlay"><div data-key-scope="conversation"><span id="x"></span></div></div>';
    expect(domScopes(document.getElementById('x'))).toEqual(['conversation', 'overlay', 'app', 'global']);
    expect(domScopes(document)).toEqual(['app', 'global']);
  });
  test('the nearest scope wins: panel search in a panel, global search outside it', () => {
    const r = rig(); off = r.off;
    r.d.setBindings({ 'search.panel': 'Mod+KeyF', 'search.global': 'Mod+KeyF' });
    const panel = vi.fn(); const global = vi.fn();
    r.d.subscribe('search.panel', panel); r.d.subscribe('search.global', global);
    document.body.innerHTML = '<div data-key-scope="conversation"><button id="in"></button></div><button id="out"></button>';
    press(document.getElementById('in')!, { code: 'KeyF', metaKey: true });
    expect([panel.mock.calls.length, global.mock.calls.length]).toEqual([1, 0]);
    press(document.getElementById('out')!, { code: 'KeyF', metaKey: true });
    expect([panel.mock.calls.length, global.mock.calls.length]).toEqual([1, 1]);
  });
  test('a panel-scoped action does not fire outside its panel', () => {
    const r = rig(); off = r.off;
    const fn = vi.fn();
    r.d.subscribe('search.panel', fn);
    document.body.innerHTML = '<div data-key-scope="terminal"><i id="t"></i></div><i id="o"></i>';
    expect(press(document.getElementById('t')!, { code: 'KeyF', metaKey: true }).defaultPrevented).toBe(false);
    expect(press(document.getElementById('o')!, { code: 'KeyF', metaKey: true }).defaultPrevented).toBe(false);
    expect(fn).not.toHaveBeenCalled();
  });
});

describe('not handled', () => {
  test('an unbound chord is not handled and not preventDefaulted', () => {
    const r = rig(); off = r.off;
    r.d.subscribe('app.mute', vi.fn());
    const ev = press(document.body, { code: 'KeyZ', metaKey: true });
    expect(ev.defaultPrevented).toBe(false);
  });
  test('a bound chord with no subscriber is not preventDefaulted either', () => {
    const r = rig(); off = r.off;
    expect(press(document.body, MOD_M).defaultPrevented).toBe(false);
  });
  test('an unbound action (override null) does not fire on its old chord', () => {
    const r = rig(); off = r.off;
    const fn = vi.fn(); r.d.subscribe('app.mute', fn);
    r.d.applyOverrides({ 'app.mute': { mac: null } });
    expect(press(document.body, MOD_M).defaultPrevented).toBe(false);
    expect(fn).not.toHaveBeenCalled();
  });
  test('a composing key press is ignored', () => {
    const r = rig(); off = r.off;
    const fn = vi.fn(); r.d.subscribe('app.mute', fn);
    press(document.body, { ...MOD_M, isComposing: true });
    expect(fn).not.toHaveBeenCalled();
  });
  test('a handler that returns false declines, and the next candidate gets the key', () => {
    const r = rig(); off = r.off;
    r.d.setBindings({ 'search.panel': 'Mod+KeyF', 'search.global': 'Mod+KeyF' });
    const global = vi.fn();
    r.d.subscribe('search.panel', () => false); r.d.subscribe('search.global', global);
    document.body.innerHTML = '<div data-key-scope="feed"><b id="x"></b></div>';
    const ev = press(document.getElementById('x')!, { code: 'KeyF', metaKey: true });
    expect(global).toHaveBeenCalledOnce(); expect(ev.defaultPrevented).toBe(true);
  });
});

describe('text fields', () => {
  test('a bare key is ignored while an input has focus, and fires elsewhere', () => {
    const r = rig(); off = r.off;
    const fn = vi.fn(); r.d.subscribe('app.mute', fn);
    r.d.setBindings({ 'app.mute': 'KeyM' }); // bypasses the editor's checks on purpose
    document.body.innerHTML = '<input id="i"><textarea id="t"></textarea><div id="d"></div>';
    for (const id of ['i', 't']) expect(press(document.getElementById(id)!, { code: 'KeyM' }).defaultPrevented).toBe(false);
    expect(fn).not.toHaveBeenCalled();
    expect(press(document.getElementById('d')!, { code: 'KeyM' }).defaultPrevented).toBe(true);
    expect(fn).toHaveBeenCalledOnce();
  });
  test('a modified chord fires from an input, and an inInput action fires bare', () => {
    const r = rig(); off = r.off;
    const mute = vi.fn(); const send = vi.fn();
    r.d.subscribe('app.mute', mute); r.d.subscribe('conversation.send', send);
    document.body.innerHTML = '<div data-key-scope="conversation"><textarea id="t"></textarea></div>';
    const t = document.getElementById('t')!;
    press(t, MOD_M); press(t, { code: 'Enter' });
    expect(mute).toHaveBeenCalledOnce(); expect(send).toHaveBeenCalledOnce();
  });
});

describe('overlay stack', () => {
  test('only the topmost overlay receives Escape, and the one below gets it once the top unsubscribes', () => {
    const r = rig(); off = r.off;
    const below = vi.fn(); const top = vi.fn();
    r.d.subscribe('overlay.close', below);
    const popTop = r.d.subscribe('overlay.close', top);
    press(document.body, { code: 'Escape' });
    expect([below.mock.calls.length, top.mock.calls.length]).toEqual([0, 1]);
    popTop();
    press(document.body, { code: 'Escape' });
    expect([below.mock.calls.length, top.mock.calls.length]).toEqual([1, 1]);
  });
  test('an open overlay outranks the conversation box on Escape, wherever focus is', () => {
    const r = rig(); off = r.off;
    const clear = vi.fn(); const close = vi.fn();
    r.d.subscribe('conversation.clear', clear); r.d.subscribe('overlay.close', close);
    document.body.innerHTML = '<div data-key-scope="conversation"><textarea id="t"></textarea></div>';
    press(document.getElementById('t')!, { code: 'Escape' });
    expect([clear.mock.calls.length, close.mock.calls.length]).toEqual([0, 1]);
  });
  test('with no overlay open, Escape reaches the conversation box', () => {
    const r = rig(); off = r.off;
    const clear = vi.fn(); r.d.subscribe('conversation.clear', clear);
    document.body.innerHTML = '<div data-key-scope="conversation"><textarea id="t"></textarea></div>';
    press(document.getElementById('t')!, { code: 'Escape' });
    expect(clear).toHaveBeenCalledOnce();
  });
  test('an open find bar outranks an open overlay', () => {
    const r = rig(); off = r.off;
    const close = vi.fn(); const find = vi.fn();
    r.d.subscribe('overlay.close', close); r.d.subscribe('search.close', find);
    press(document.body, { code: 'Escape' });
    expect([close.mock.calls.length, find.mock.calls.length]).toEqual([0, 1]);
  });
  test('a subscriber whose `when` is false is skipped', () => {
    const r = rig(); off = r.off;
    const below = vi.fn(); const top = vi.fn();
    r.d.subscribe('overlay.close', below);
    r.d.subscribe('overlay.close', top, { when: () => false });
    press(document.body, { code: 'Escape' });
    expect([below.mock.calls.length, top.mock.calls.length]).toEqual([1, 0]);
  });
});

describe('live table', () => {
  test('an override changes dispatch without resubscribing', () => {
    const r = rig(); off = r.off;
    const fn = vi.fn(); r.d.subscribe('app.mute', fn);
    expect(press(document.body, MOD_M).defaultPrevented).toBe(true);
    expect(r.d.applyOverrides({ 'app.mute': { mac: 'Mod+Alt+KeyJ' } })).toEqual([]);
    expect(press(document.body, MOD_M).defaultPrevented).toBe(false);
    press(document.body, { code: 'KeyJ', metaKey: true, altKey: true });
    expect(fn).toHaveBeenCalledTimes(2);
  });
  test('an override naming an unknown id is dropped, reported, and moves nothing', () => {
    const r = rig(); off = r.off;
    const fn = vi.fn(); r.d.subscribe('app.mute', fn);
    expect(r.d.applyOverrides({ 'app.mut': { mac: 'Mod+Shift+KeyM' } })).toEqual(['app.mut']);
    press(document.body, MOD_M);
    expect(fn).toHaveBeenCalledOnce();
  });
  test('paused dispatch handles nothing until resumed', () => {
    const r = rig(); off = r.off;
    const fn = vi.fn(); r.d.subscribe('app.mute', fn);
    const resume = r.d.pause();
    expect(press(document.body, MOD_M).defaultPrevented).toBe(false);
    resume(); resume();
    press(document.body, MOD_M);
    expect(fn).toHaveBeenCalledOnce();
  });
  test('subscribing to an unknown action is refused and registers nothing', () => {
    const r = rig(); off = r.off;
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});
    const fn = vi.fn();
    const unsub = r.d.subscribe('app.mut', fn);
    r.d.setBindings({ 'app.mut': 'Mod+Shift+KeyM' });
    expect(press(document.body, MOD_M).defaultPrevented).toBe(false);
    expect(fn).not.toHaveBeenCalled(); expect(warn).toHaveBeenCalled();
    unsub(); warn.mockRestore();
  });
});

describe('installed listener and useAction', () => {
  const mod = dispatcher.platform === 'mac' ? { metaKey: true } : { ctrlKey: true };
  test('the window listener leaves terminal-scope events to the xterm hook', () => {
    const uninstall = installDispatcher(window); off = uninstall;
    const term = vi.fn(); const conv = vi.fn();
    const a = dispatcher.subscribe('terminal.newline', term);
    const b = dispatcher.subscribe('conversation.newline', conv);
    document.body.innerHTML = '<div data-key-scope="terminal"><textarea id="x"></textarea></div><div data-key-scope="conversation"><textarea id="c"></textarea></div>';
    const inTerm = press(document.getElementById('x')!, { code: 'Enter', shiftKey: true });
    expect(term).not.toHaveBeenCalled(); expect(inTerm.defaultPrevented).toBe(false);
    // the xterm hook passes the scope explicitly
    expect(dispatcher.handle(inTerm, { scopes: ['terminal'] })).toBe(true);
    expect(term).toHaveBeenCalledOnce();
    press(document.getElementById('c')!, { code: 'Enter', shiftKey: true });
    expect(conv).toHaveBeenCalledOnce();
    a(); b();
  });
  test('installing twice adds one listener', () => {
    const add = vi.spyOn(window, 'addEventListener');
    const u1 = installDispatcher(window); const u2 = installDispatcher(window);
    expect(u1).toBe(u2);
    expect(add.mock.calls.filter((c) => c[0] === 'keydown')).toHaveLength(1);
    u1(); add.mockRestore();
  });
  test('useAction calls the freshest handler, honours enabled, and unsubscribes on unmount', () => {
    off = installDispatcher(window);
    const seen: number[] = [];
    let setN: (n: number) => void = () => {};
    let setOn: (on: boolean) => void = () => {};
    function C() {
      const [n, sn] = useState(1); const [on, son] = useState(true);
      setN = sn; setOn = son;
      useAction('app.mute', () => { seen.push(n); }, { enabled: on });
      return null;
    }
    const { unmount } = render(<C />);
    const fire = () => press(document.body, { code: 'KeyM', shiftKey: true, ...mod });
    fire(); act(() => setN(2)); fire();
    expect(seen).toEqual([1, 2]);
    act(() => setOn(false)); expect(fire().defaultPrevented).toBe(false);
    act(() => setOn(true)); fire();
    unmount(); expect(fire().defaultPrevented).toBe(false);
    expect(seen).toEqual([1, 2, 2]);
  });
});
