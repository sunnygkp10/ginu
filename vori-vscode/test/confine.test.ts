import { describe, expect, it } from "vitest";
import * as fs from "fs";
import * as os from "os";
import * as path from "path";
import { confineFile } from "../src/confine";

function tree() {
  const base = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "vori-confine-")));
  const root = path.join(base, "app");
  const evil = path.join(base, "app-evil");
  fs.mkdirSync(path.join(root, "src"), { recursive: true });
  fs.mkdirSync(evil);
  fs.writeFileSync(path.join(root, "src", "parse.ts"), "x\n");
  fs.writeFileSync(path.join(base, "secret.txt"), "s\n");
  fs.writeFileSync(path.join(evil, "x.ts"), "x\n");
  fs.symlinkSync(path.join(base, "secret.txt"), path.join(root, "link-out"));
  fs.symlinkSync(path.join(root, "src", "parse.ts"), path.join(root, "link-in"));
  return { base, root, evil };
}

describe("confineFile", () => {
  it("accepts a file inside a workspace folder, absolute or relative", async () => {
    const { root } = tree();
    const abs = path.join(root, "src", "parse.ts");
    expect(await confineFile(abs, [root])).toBe(abs);
    expect(await confineFile("src/parse.ts", [root])).toBe(abs);
  });

  it("refuses ../ out of the folder", async () => {
    const { root } = tree();
    expect(await confineFile("../secret.txt", [root])).toBeNull();
    expect(await confineFile(path.join(root, "..", "secret.txt"), [root])).toBeNull();
  });

  it("refuses a symlink inside the folder that points out of it", async () => {
    const { root } = tree();
    expect(await confineFile("link-out", [root])).toBeNull();
  });

  it("follows a symlink that stays inside", async () => {
    const { root } = tree();
    expect(await confineFile("link-in", [root])).toBe(path.join(root, "src", "parse.ts"));
  });

  it("refuses a sibling folder that merely shares the prefix", async () => {
    const { root, evil } = tree();
    expect(await confineFile(path.join(evil, "x.ts"), [root])).toBeNull();
  });

  it("refuses what doesn't exist, directories, NUL bytes and no roots", async () => {
    const { root } = tree();
    expect(await confineFile("src/nope.ts", [root])).toBeNull();
    expect(await confineFile("src", [root])).toBeNull();
    expect(await confineFile("src/parse.ts\0", [root])).toBeNull();
    expect(await confineFile(path.join(root, "src", "parse.ts"), [])).toBeNull();
  });

  it("tries every workspace folder in order", async () => {
    const { root, evil } = tree();
    expect(await confineFile("x.ts", [root, evil])).toBe(path.join(evil, "x.ts"));
  });
});
