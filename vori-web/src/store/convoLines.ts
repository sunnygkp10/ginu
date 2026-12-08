/** Conversation-slice line diffing, shared by the transcript and anything
 *  that needs to know a new line arrived. */

export type ConvoLine = { kind: string; text: string };

/** Index of the first line in `next` that was not in `prev`. The server
 *  bounds the slice by appending then trimming the head, so at the cap the
 *  length never changes — `prev`'s tail overlaps `next`'s head, shifted by
 *  however many lines were trimmed. Find the smallest such shift. When
 *  nothing overlaps (a wholesale replace) every line counts as new. */
export function firstNewLine(prev: ConvoLine[], next: ConvoLine[]): number {
  for (let d = 0; d <= prev.length; d++) {
    const n = prev.length - d;
    if (n > next.length) continue;
    let same = true;
    for (let j = 0; j < n; j++) {
      if (prev[d + j].kind !== next[j].kind || prev[d + j].text !== next[j].text) { same = false; break; }
    }
    if (same) return n;
  }
  return 0;
}
