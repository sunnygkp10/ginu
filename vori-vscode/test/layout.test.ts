import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { supportsSecondarySidebar } from "../src/layout";
import { LAUNCHER_VIEW_ID, VIEW_ID } from "../src/constants";

const pkg = JSON.parse(readFileSync(join(__dirname, "..", "package.json"), "utf8"));

describe("layout", () => {
  it("honours the secondary sidebar from 1.106", () => {
    for (const v of ["1.106.0", "1.106.3", "1.107.0", "1.120.1-insider", "2.0.0"]) expect(supportsSecondarySidebar(v), v).toBe(true);
    for (const v of ["1.90.0", "1.105.9", "0.9.0", "", "nonsense"]) expect(supportsSecondarySidebar(v), v).toBe(false);
  });

  it("puts the icon in the activity bar and the chat view in the secondary sidebar", () => {
    const c = pkg.contributes;
    expect(c.viewsContainers.activitybar.map((x: { id: string }) => x.id)).toEqual(["vori"]);
    expect(c.viewsContainers.secondarySidebar.map((x: { id: string }) => x.id)).toEqual(["voriChat"]);
    expect(c.views.voriChat.map((x: { id: string }) => x.id)).toEqual([VIEW_ID]);
    expect(c.views.vori.map((x: { id: string }) => x.id)).toEqual([LAUNCHER_VIEW_ID]);
    expect(pkg.engines.vscode).toBe("^1.90.0"); // older editors fall back to the left-hand chat
  });
});
