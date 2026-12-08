import { describe, expect, it } from "vitest";
import { parsePageMessage } from "../src/protocol";

describe("parsePageMessage", () => {
  it("accepts each v1 shape", () => {
    expect(parsePageMessage({ v: 1, type: "ready", acts: ["ide_open"] })?.type).toBe("ready");
    expect(parsePageMessage({ v: 1, type: "status", state: "busy",
      tabs: [{ id: "t1", title: "parser fix", state: "busy" }], front: "t1" })?.type).toBe("status");
    expect(parsePageMessage({ v: 1, type: "open", path: "src/a.ts", line: 88 }))
      .toEqual({ v: 1, type: "open", path: "src/a.ts", line: 88 });
    expect(parsePageMessage({ v: 1, type: "open", path: "src/a.ts" })).toEqual({ v: 1, type: "open", path: "src/a.ts", line: null });
    expect(parsePageMessage({ v: 1, type: "confirmPaths", id: 3, paths: ["a.ts"] })?.type).toBe("confirmPaths");
    expect(parsePageMessage({ v: 1, type: "reveal" })?.type).toBe("reveal");
    expect(parsePageMessage({ v: 1, type: "focusEditor" })?.type).toBe("focusEditor");
    expect(parsePageMessage({ v: 1, type: "notify", key: "ask-1", level: "warning", text: "vori wants to run git push",
      actions: [{ id: "allow", label: "Allow" }, { id: "deny", label: "Deny" }], when: "hidden" })?.type).toBe("notify");
    expect(parsePageMessage({ v: 1, type: "openVori", path: "/tasks?task=port-tests" })?.type).toBe("openVori");
  });

  it("drops an unknown type, a wrong version, and non-objects", () => {
    expect(parsePageMessage({ v: 1, type: "exec", cmd: "rm -rf /" })).toBeNull();
    expect(parsePageMessage({ v: 2, type: "reveal" })).toBeNull();
    expect(parsePageMessage({ type: "reveal" })).toBeNull();
    expect(parsePageMessage(null)).toBeNull();
    expect(parsePageMessage("reveal")).toBeNull();
    expect(parsePageMessage([1])).toBeNull();
  });

  it("drops bad fields rather than coercing them", () => {
    expect(parsePageMessage({ v: 1, type: "open", path: "a.ts", line: 0 })).toBeNull();
    expect(parsePageMessage({ v: 1, type: "open", path: "a.ts", line: 1.5 })).toBeNull();
    expect(parsePageMessage({ v: 1, type: "open", path: "" })).toBeNull();
    expect(parsePageMessage({ v: 1, type: "open", path: "x".repeat(5000) })).toBeNull();
    expect(parsePageMessage({ v: 1, type: "status", state: "busy", tabs: [{ id: "../x", title: "", state: "idle" }], front: null })).toBeNull();
    expect(parsePageMessage({ v: 1, type: "status", state: "weird", tabs: [], front: null })).toBeNull();
    expect(parsePageMessage({ v: 1, type: "status", state: "idle", tabs: [], front: "bad id" })).toBeNull();
    expect(parsePageMessage({ v: 1, type: "notify", key: "k", level: "error", text: "t", actions: [], when: "always" })).toBeNull();
    expect(parsePageMessage({ v: 1, type: "notify", key: "k", level: "info", text: "t", when: "always",
      actions: [1, 2, 3, 4].map((i) => ({ id: `a${i}`, label: `A${i}` })) })).toBeNull();
  });

  it("opens only http, https and mailto links from a reply", () => {
    const ok = (url: string) => parsePageMessage({ v: 1, type: "openExternal", url })?.type === "openExternal";
    expect(ok("https://code.visualstudio.com/docs")).toBe(true);
    expect(ok("http://example.com/a?b=1")).toBe(true);
    expect(ok("mailto:a@example.com")).toBe(true);
    for (const bad of ["javascript:alert(1)", "file:///etc/passwd", "vscode://vori-dev.vori/open", "data:text/html,x",
                       "/relative", "//evil.example", "https://", "https://a b", "ftp://x.example", "https://x.example/\n", ""]) {
      expect(ok(bad), bad).toBe(false);
    }
    expect(parsePageMessage({ v: 1, type: "openExternal" })).toBeNull();
  });

  it("keeps openVori on vori's own origin", () => {
    expect(parsePageMessage({ v: 1, type: "openVori", path: "//evil.example/x" })).toBeNull();
    expect(parsePageMessage({ v: 1, type: "openVori", path: "/\\evil.example" })).toBeNull();
    expect(parsePageMessage({ v: 1, type: "openVori", path: "https://evil.example" })).toBeNull();
    expect(parsePageMessage({ v: 1, type: "openVori", path: "javascript:alert(1)" })).toBeNull();
    expect(parsePageMessage({ v: 1, type: "openVori", path: "/tasks x" })).toBeNull();
  });
});
