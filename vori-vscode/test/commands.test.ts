import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

const root = join(__dirname, "..");
const pkg = JSON.parse(readFileSync(join(root, "package.json"), "utf8"));
const source = readFileSync(join(root, "src", "extension.ts"), "utf8");

describe("commands", () => {
  it("contributes 'Ginu: Open Chat' with a default keybinding on every platform", () => {
    const cmd = pkg.contributes.commands.find((c: { command: string }) => c.command === "vori.openChat");
    expect(cmd).toMatchObject({ title: "Open Chat", category: "Ginu" });
    const key = pkg.contributes.keybindings.find((k: { command: string }) => k.command === "vori.openChat");
    expect(key.key).toBe("ctrl+alt+g");
    expect(key.mac).toBe("alt+cmd+g");
    expect(key.when).toBeUndefined(); // works from anywhere, not only with an editor focused
  });

  it("gives no two commands the same key", () => {
    const seen = new Set<string>();
    for (const k of pkg.contributes.keybindings as { key: string; mac?: string; when?: string }[]) {
      for (const id of [`k:${k.key}:${k.when ?? ""}`, `m:${k.mac ?? k.key}:${k.when ?? ""}`]) {
        expect(seen.has(id), id).toBe(false);
        seen.add(id);
      }
    }
  });

  it("registers every command it contributes", () => {
    for (const c of pkg.contributes.commands as { command: string }[]) {
      expect(source, c.command).toContain(`registerCommand("${c.command}"`);
    }
  });
});
