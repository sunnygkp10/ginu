/**
 * Root-absolute references that break a bundle served under a path prefix.
 * The phone UI is published once per app version and served from
 * `/ui/<version>/` (D5), so nothing it
 * emits may point at the site root: the root belongs to the frozen legacy
 * bundle. Vite rewrites what it owns when `--base` is set, but not the CSS
 * in `public/` nor a string literal handed to `addModule`, which is how
 * these slip through. Every pattern here is a form one of those leaks takes.
 */

const ROOT_REFERENCES: readonly [label: string, pattern: RegExp][] = [
  ['"/assets/', /["'`]\/assets\//],
  ["'/fonts/", /["'`(]\/fonts\//],
  ['/audio-*-worklet.js', /["'`(]\/audio-[\w-]*worklet\.js/],
];

/** The root-absolute references still present in one emitted file's text,
 *  by label. Empty means the file is safe under a prefix. */
export function rootReferences(text: string): string[] {
  return ROOT_REFERENCES.filter(([, pattern]) => pattern.test(text)).map(([label]) => label);
}

const CHECKED = /\.(html|css|js|mjs|webmanifest)$/;

/** Files in an output tree (name -> text) that still reference the root. */
export function offendingFiles(files: Record<string, string>): Record<string, string[]> {
  const out: Record<string, string[]> = {};
  for (const [name, text] of Object.entries(files)) {
    if (!CHECKED.test(name)) continue;
    const found = rootReferences(text);
    if (found.length > 0) out[name] = found;
  }
  return out;
}
