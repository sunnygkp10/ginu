import { describe, expect, it } from "vitest";
import { renderHtml, THEME_VARS, UI_COMMANDS, type PanelView } from "../src/html";

const ORIGIN = "http://127.0.0.1:8765";
const ALL: PanelView[] = [
  { kind: "checking" }, { kind: "launcher" }, { kind: "remote" }, { kind: "noFolder" }, { kind: "setup" }, { kind: "notRunning" },
  { kind: "starting", by: "this" }, { kind: "starting", by: "other" }, { kind: "starting", by: "command" },
  { kind: "notInstalled" }, { kind: "didntStart", by: "this" }, { kind: "didntStart", by: "command" },
  { kind: "portBusy", port: 8765 }, { kind: "tooOld", version: "0.0.9" }, { kind: "stopped" }, { kind: "blocked" },
  { kind: "connected", src: `${ORIGIN}/ide/new?host=vscode` },
];

describe("renderHtml", () => {
  it("allows scripts and styles by nonce only and frames nothing but vori", () => {
    for (const v of ALL) {
      const html = renderHtml(v, "N0NCE", ORIGIN);
      const csp = /content="([^"]+)"/.exec(html)![1];
      expect(csp).toBe(`default-src 'none'; script-src 'nonce-N0NCE'; style-src 'nonce-N0NCE'; frame-src ${ORIGIN}`);
      for (const tag of html.match(/<(script|style)\b[^>]*>/g) ?? []) expect(tag).toContain('nonce="N0NCE"');
    }
  });

  it("only offers buttons the host answers", () => {
    for (const v of ALL) {
      for (const m of renderHtml(v, "n", ORIGIN).matchAll(/data-cmd="([^"]+)"/g)) {
        expect(UI_COMMANDS).toContain(m[1]);
      }
    }
  });

  it("escapes what it shows", () => {
    const html = renderHtml({ kind: "tooOld", version: '<img src=x onerror="a()">' }, "n", ORIGIN);
    expect(html).not.toContain("<img");
    const framed = renderHtml({ kind: "connected", src: `${ORIGIN}/ide/new?folder="><script>` }, "n", ORIGIN);
    expect(framed).not.toContain('"><script>');
  });

  it("writes no font size of its own", () => {
    for (const v of ALL) expect(renderHtml(v, "n", ORIGIN)).not.toMatch(/font-size:\s*\d/);
  });

  describe("the bridge script, run", () => {
    // Executes the connected page's script against fake window objects, so
    // the checks are behaviour, not text.
    function boot() {
      const html = renderHtml(ALL[ALL.length - 1], "n", ORIGIN);
      const script = /<script nonce="n">([\s\S]*?)<\/script>/.exec(html)![1];
      const toHost: unknown[] = [];
      const toFrame: { msg: unknown; target: string }[] = [];
      const timers: (() => void)[] = [];
      let onMessage: (ev: unknown) => void = () => {};
      const frameWin = { postMessage: (msg: unknown, target: string) => toFrame.push({ msg, target }) };
      const observers: unknown[] = [];
      class FakeObserver { observe(el: unknown) { observers.push(el); } }
      let bodyClass = "vscode-dark";
      const vsVars: Record<string, string> = { "--vscode-foreground": " #ccc ", "--vscode-button-background": "#0e639c" };
      const fakeEl = { classList: { contains: (c: string) => c === bodyClass } };
      const fakeWindow = { addEventListener: (_: string, fn: (ev: unknown) => void) => { onMessage = fn; } };
      const fakeDoc = {
        getElementById: () => ({ contentWindow: frameWin, addEventListener: () => {} }),
        documentElement: fakeEl, body: fakeEl,
      };
      new Function("acquireVsCodeApi", "document", "window", "setTimeout", "MutationObserver", "getComputedStyle", script)(
        () => ({ postMessage: (m: unknown) => toHost.push(m) }), fakeDoc, fakeWindow,
        (fn: () => void) => timers.push(fn), FakeObserver,
        () => ({ getPropertyValue: (n: string) => vsVars[n] ?? "" }));
      return { toHost, toFrame, timers, frameWin, observers, setKind: (c: string) => { bodyClass = c; },
               send: (ev: unknown) => onMessage(ev) };
    }

    it("relays a v1 message from the iframe at vori's origin", () => {
      const b = boot();
      b.send({ source: b.frameWin, origin: ORIGIN, data: { v: 1, type: "reveal" } });
      expect(b.toHost).toEqual([{ from: "page", msg: { v: 1, type: "reveal" } }]);
    });

    it("drops the iframe's messages from any other origin, or without the envelope", () => {
      const b = boot();
      b.send({ source: b.frameWin, origin: "https://evil.example", data: { v: 1, type: "reveal" } });
      b.send({ source: b.frameWin, origin: ORIGIN, data: { type: "reveal" } });
      b.send({ source: b.frameWin, origin: ORIGIN, data: "reveal" });
      expect(b.toHost).toEqual([]);
    });

    it("never relays a message from anything but the iframe up to the host", () => {
      const b = boot();
      b.send({ source: {}, origin: ORIGIN, data: { v: 1, type: "reveal" } });
      expect(b.toHost).toEqual([]);
    });

    it("posts host messages down only to vori's origin", () => {
      const b = boot();
      b.send({ source: null, origin: "vscode-webview://x", data: { to: "page", msg: { v: 1, type: "showTab", tab: "t1" } } });
      b.send({ source: null, origin: "vscode-webview://x", data: { msg: { v: 1 } } });
      expect(b.toFrame).toEqual([{ msg: { v: 1, type: "showTab", tab: "t1" }, target: ORIGIN }]);
    });

    it("sends the page the theme's variables and kind when it says ready", () => {
      const b = boot();
      b.setKind("vscode-high-contrast-light");
      b.send({ source: b.frameWin, origin: ORIGIN, data: { v: 1, type: "ready", acts: [] } });
      expect(b.toFrame).toEqual([{ target: ORIGIN, msg: { v: 1, type: "vars", kind: "high-contrast-light",
        vars: { "--vscode-foreground": "#ccc", "--vscode-button-background": "#0e639c" } } }]);
      expect(b.observers.length).toBe(2);
    });

    it("reports a blocked iframe when the page never says ready, and not when it does", () => {
      const silent = boot();
      silent.timers.forEach((t) => t());
      expect(silent.toHost).toEqual([{ from: "ui", cmd: "blocked" }]);
      const live = boot();
      live.send({ source: live.frameWin, origin: ORIGIN, data: { v: 1, type: "ready", acts: [] } });
      live.timers.forEach((t) => t());
      expect(live.toHost).toEqual([{ from: "page", msg: { v: 1, type: "ready", acts: [] } }]);
    });
  });

  it("hands the framed page the theme variables it maps from, and again on change", () => {
    const html = renderHtml({ kind: "connected", src: `${ORIGIN}/ide/new` }, "n", ORIGIN);
    expect(html).toContain('type: "vars"');
    expect(html).toContain("MutationObserver");
    for (const n of ["--vscode-foreground", "--vscode-sideBar-background", "--vscode-button-background",
                     "--vscode-input-background", "--vscode-font-family", "--vscode-contrastBorder"]) {
      expect(THEME_VARS).toContain(n);
      expect(html).toContain(n);
    }
    expect(THEME_VARS.every((n) => /^--vscode-[A-Za-z-]+$/.test(n))).toBe(true);
  });
});
