// Where the chat lives (VS Code 1.106 added `viewsContainers.secondarySidebar`).
//
// The activity-bar icon stays on the left, as people expect. The chat view
// itself is contributed to the right-hand (secondary) sidebar, so it sits
// beside the editor and the file tree stays free. A view can be in one
// container only, so the left icon opens a small launcher that sends you to
// the chat. On a VS Code older than 1.106 the manifest key is ignored, the
// chat view has no home, and the launcher becomes the chat instead.

export const SECONDARY_SIDEBAR_SINCE = [1, 106] as const;

/** Does this VS Code (`vscode.version`) honour `secondarySidebar`? An
 *  unparseable version answers no: the left-hand chat always works. */
export function supportsSecondarySidebar(version: string): boolean {
  const m = /^(\d+)\.(\d+)/.exec(version);
  if (!m) return false;
  const major = Number(m[1]), minor = Number(m[2]);
  const [wantMajor, wantMinor] = SECONDARY_SIDEBAR_SINCE;
  return major > wantMajor || (major === wantMajor && minor >= wantMinor);
}
