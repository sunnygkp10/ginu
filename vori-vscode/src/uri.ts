// `vscode://<publisher>.vori/open?tab=<id>` (design §5, T20): the app's orbit
// sends a click on a tab's satellite here. It reveals the panel and brings
// that tab forward. An id this folder doesn't have is refused — it never
// opens some other tab instead (decision 0035).

import { TAB_ID_RE } from "./protocol";

export type UriIntent =
  | { kind: "open"; tab: string | null }
  | { kind: "refuse"; reason: string };

export function parseVoriUri(path: string, query: string): UriIntent {
  if (path !== "/open" && path !== "/open/") return { kind: "refuse", reason: "unknown link" };
  const params = new URLSearchParams(query);
  const tabs = params.getAll("tab");
  if (tabs.length === 0) return { kind: "open", tab: null };
  if (tabs.length > 1 || !TAB_ID_RE.test(tabs[0])) return { kind: "refuse", reason: "bad chat id" };
  return { kind: "open", tab: tabs[0] };
}

export type TabResolution = "show" | "unknown" | "pending";

/** `known` is the tab list the page last reported, or null before the page
 *  has reported at all (the caller holds the request until it does). */
export function resolveTab(tab: string, known: readonly string[] | null): TabResolution {
  if (known === null) return "pending";
  return known.includes(tab) ? "show" : "unknown";
}
