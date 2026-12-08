import { describe, expect, it } from "vitest";
import { parseVoriUri, resolveTab } from "../src/uri";

describe("parseVoriUri", () => {
  it("opens the panel, with or without a tab", () => {
    expect(parseVoriUri("/open", "")).toEqual({ kind: "open", tab: null });
    expect(parseVoriUri("/open", "tab=t_01abc")).toEqual({ kind: "open", tab: "t_01abc" });
  });
  it("refuses anything else", () => {
    expect(parseVoriUri("/run", "tab=x").kind).toBe("refuse");
    expect(parseVoriUri("/open", "tab=../x").kind).toBe("refuse");
    expect(parseVoriUri("/open", "tab=").kind).toBe("refuse");
    expect(parseVoriUri("/open", "tab=a&tab=b").kind).toBe("refuse");
  });
});

describe("resolveTab", () => {
  it("shows a tab the folder has", () => expect(resolveTab("a", ["a", "b"])).toBe("show"));
  it("refuses an unknown tab rather than opening another", () => expect(resolveTab("z", ["a", "b"])).toBe("unknown"));
  it("waits for the page when it hasn't reported yet", () => expect(resolveTab("a", null)).toBe("pending"));
});
