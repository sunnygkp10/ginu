import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { renderHtml, type PanelView } from "../src/html";

const root = join(__dirname, "..");
const pkg = JSON.parse(readFileSync(join(root, "package.json"), "utf8"));

/** Setting keys and command ids stay `vori.*` (they are identifiers, and a
 *  rename would silently drop people's settings); words people read say Ginu. */
const stripIdentifiers = (s: string) => s.replace(/`?\bvori\.[A-Za-z]+\b`?/g, "");

describe("the product is called Ginu wherever a person reads it", () => {
  it("in the manifest", () => {
    const c = pkg.contributes;
    const shown: string[] = [pkg.displayName, pkg.description, c.configuration.title];
    for (const v of c.viewsContainers.activitybar) shown.push(v.title);
    for (const vs of Object.values<{ name: string }[]>(c.views)) for (const v of vs) shown.push(v.name);
    for (const cmd of c.commands) shown.push(cmd.title, cmd.category);
    for (const p of Object.values<{ description?: string; markdownDescription?: string }>(c.configuration.properties)) {
      shown.push(p.description ?? p.markdownDescription ?? "");
    }
    for (const s of shown) expect(stripIdentifiers(s), s).not.toMatch(/\bvori\b/i);
    expect(c.viewsContainers.activitybar[0].title).toBe("Ginu");
  });

  it("in the README's readable text", () => {
    const readme = readFileSync(join(root, "README.md"), "utf8").split("\n---\n")[0];
    expect(stripIdentifiers(readme)).not.toMatch(/\bvori\b/i);
  });

  it("on every state page", () => {
    const origin = "http://127.0.0.1:8765";
    const views: PanelView[] = [
      { kind: "checking" }, { kind: "launcher" }, { kind: "remote" }, { kind: "noFolder" }, { kind: "setup" }, { kind: "notRunning" },
      { kind: "starting", by: "this" }, { kind: "starting", by: "other" }, { kind: "notInstalled" },
      { kind: "didntStart", by: "command" }, { kind: "portBusy", port: 8765 }, { kind: "tooOld", version: "" },
      { kind: "stopped" }, { kind: "blocked" },
    ];
    for (const v of views) {
      const body = renderHtml(v, "n", origin).split("<body>")[1].split("<script")[0];
      expect(stripIdentifiers(body.replace(/<[^>]+>/g, " ")), v.kind).not.toMatch(/\bvori\b/i);
    }
  });
});
