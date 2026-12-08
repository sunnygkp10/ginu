/**
 * Agent tail lines → ANSI, matching the export's card body.
 *
 * There is not a colour in this file. Every name below is an ANSI SLOT, and
 * Term's palette (terminal/Term.tsx) binds each slot to a theme variable —
 * so what is written here as "thinking" arrives on screen as --thinking, in
 * whichever of the four themes is live. That indirection is the whole point:
 * a hex here would be right in void and wrong in paper.
 *
 * This used to colour the ⟩ glyph and stop, which left every line reading as
 * one flat run of text — the verb that says WHAT the agent is doing had the
 * same weight as the path it is doing it to. A tail is scanned, not read, so
 * the verb carries the colour and the argument recedes.
 */

const RESET = '\x1b[0m';
const BOLD = '\x1b[1m';

/** ANSI slot → the theme variable Term binds it to. Named for the token, not
 *  the colour, so this file never has an opinion about what "blue" is. */
const INK = {
  thinking: '\x1b[34m',   // --thinking
  speaking: '\x1b[33m',   // --speaking
  listening: '\x1b[36m',  // --listening
  accent: '\x1b[35m',     // --accent
  ok: '\x1b[32m',         // --ok
  faint: '\x1b[90m',      // --fg-faint
  you: '\x1b[38;5;16m',  // --you (Term's extendedAnsi[0])
} as const;

const FAINT = INK.faint;

/** Verb → token, grouped by what the agent is actually DOING, not by tool
 *  name: reading and searching are the same act to someone scanning, and
 *  writing is the one worth catching your eye. */
const VERB_INK: Record<string, string> = {
  // looking
  Read: INK.thinking, Glob: INK.thinking, Grep: INK.thinking,
  WebFetch: INK.thinking, WebSearch: INK.thinking, NotebookRead: INK.thinking,
  // changing — the one worth noticing, so it takes the loudest token
  Edit: INK.speaking, Write: INK.speaking, NotebookEdit: INK.speaking,
  MultiEdit: INK.speaking,
  // running
  Bash: INK.listening, BashOutput: INK.listening, KillShell: INK.listening,
  // delegating
  Task: INK.accent, Agent: INK.accent,
};

/** Absolute paths inside a task worktree are mostly boilerplate — every one
 *  of them opens with the same forty characters. Keep the part that differs. */
function shortenPaths(detail: string): string {
  return detail
    .replace(/\/Users\/[^/\s]+\/\.vori\/worktrees\/[^/\s]+\//g, '')
    .replace(/\/Users\/[^/\s]+\/code\/[^/\s]+\//g, '');
}

/** The gutter of a message sent to the agent, as vori/workers.py echoes it
 *  into the tail (SENT_GUTTER). Change both together. */
export const SENT_GUTTER = '▌ ';

export function colorizeTailLine(line: string): string {
  const trimmed = line.trimStart();

  // something the user sent to this agent: the user's hue, the header bold — checked
  // first, because their words can contain "permission" or a verb
  if (line.startsWith(SENT_GUTTER)) {
    const body = line.slice(SENT_GUTTER.length);
    const head = /^you {2}sent to /.test(body);
    return `${INK.you}${head ? BOLD : ''}${line}${RESET}`;
  }

  // a parked permission is the one line that must never be scanned past
  if (/permission/i.test(line)) {
    return `${INK.speaking}${line}${RESET}`;
  }
  // the CLI's own continuation rows: present, not read
  if (trimmed.startsWith('⎿')) {
    return `${FAINT}${line}${RESET}`;
  }

  // `⟩ Read  some/path` / `⏺ Bash  git status` — glyph, verb, argument
  const m = /^([⏺⟩])(\s+)(\S+)(\s+)?([\s\S]*)$/.exec(trimmed);
  if (m) {
    const [, glyph, gap, verb, gap2 = '', rest] = m;
    const indent = line.slice(0, line.indexOf(trimmed[0]));
    const colour = VERB_INK[verb] ?? INK.ok;
    const detail = rest ? `${FAINT}${shortenPaths(rest)}${RESET}` : '';
    return `${indent}${FAINT}${glyph}${RESET}${gap}${colour}${BOLD}${verb}${RESET}${gap2}${detail}`;
  }

  // the agent's own prose. Markdown reaches us raw, and **bold** is how it
  // marks the headings of a report — worth keeping, not worth a parser.
  if (/\*\*/.test(line)) {
    return line.replace(/\*\*([^*]+)\*\*/g, `${BOLD}$1${RESET}`);
  }
  return line;
}
