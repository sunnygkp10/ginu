/**
 * The scene-cut video form of a recorded explainer: the document the Mac
 * serves at `/page/<id>/<version>/scenes` (vori/pages/scenes.py `resolve`)
 * and the pure functions that turn ONE number — the audio element's
 * current time — into everything on screen: which scene, which of its
 * builds are in, which chapter, which caption and how much of it is said.
 *
 * Nothing here keeps state of its own, so a seek, a speed change or a
 * chapter jump cannot leave picture and voice disagreeing: the picture is
 * recomputed from wherever the audio now is.
 */

export interface SceneItem {
  t: number; label: string; note?: string;
  value?: number | string; text?: string; weight?: number;
  lines?: SceneItem[];
}

export type PartKind = 'layers' | 'flow' | 'bars' | 'stats' | 'compare' | 'points'
  | 'segments' | 'code' | 'note';

export interface ScenePart {
  kind: PartKind; t: number; caption?: string;
  items?: SceneItem[]; text?: string; unit?: string; focus?: number;
}

export interface Scene {
  id: string; t: number; end: number; headline: string; kicker?: string; parts: ScenePart[];
}

export interface Caption { t0: number; t1: number; text: string; cues: [number, number][] }

export interface SceneChapter { id: string; title: string; start: number }

export interface SceneDoc {
  v: number; duration: number; chapters: SceneChapter[]; scenes: Scene[]; captions: Caption[];
}

/** A served document, checked just enough that nothing downstream
 *  dereferences a missing field; anything else is `null` (the page then
 *  plays the old way). */
export function asSceneDoc(raw: unknown): SceneDoc | null {
  const d = raw as Partial<SceneDoc> | null;
  if (!d || typeof d !== 'object' || !Array.isArray(d.scenes) || !d.scenes.length) return null;
  if (typeof d.duration !== 'number' || !(d.duration > 0)) return null;
  const ok = d.scenes.every((s) => s && typeof s.t === 'number' && typeof s.end === 'number'
    && typeof s.headline === 'string' && Array.isArray(s.parts));
  if (!ok) return null;
  return {
    v: Number(d.v) || 1, duration: d.duration, scenes: d.scenes,
    chapters: Array.isArray(d.chapters) ? d.chapters : [],
    captions: Array.isArray(d.captions) ? d.captions : [],
  };
}

/** Index of the scene on screen at `t`: the last one started. Exactly one,
 *  always — before the first cue it is the first, past the end the last. */
export function sceneIndexAt(doc: SceneDoc, t: number): number {
  let k = 0;
  for (let i = 0; i < doc.scenes.length; i++) if (doc.scenes[i].t <= t) k = i;
  return k;
}

/** Has a build at time `at` happened by `t`? One comparison, used for every
 *  part, item and line, so a seek backwards un-builds as surely as playing
 *  forwards builds. */
export const isBuilt = (at: number, t: number): boolean => t >= at;

/** The caption being voiced at `t` and how many of its characters are said
 *  (the same word clock as the karaoke: a cue lights the word starting at
 *  its time). Null in a pause between sentences. */
export function captionAt(doc: SceneDoc, t: number): { text: string; said: number } | null {
  for (const c of doc.captions) {
    if (t < c.t0) break;
    if (t <= c.t1) {
      let said = 0;
      for (const [at, chars] of c.cues) {
        if (at > t) break;
        said = chars;
      }
      return { text: c.text, said: Math.min(Math.max(said, 0), c.text.length) };
    }
  }
  return null;
}

/** The sentence index holding `t` (pauses belong to the sentence before),
 *  or -1 before the first: what the Mac is told is being voiced. */
export function sentenceIndexAt(doc: SceneDoc, t: number): number {
  let k = -1;
  for (let i = 0; i < doc.captions.length; i++) if (doc.captions[i].t0 <= t) k = i;
  return k;
}

/** `m:ss`, or `h:mm:ss` past an hour. */
export function clock(s: number): string {
  const t = Math.max(0, Math.floor(s));
  const h = Math.floor(t / 3600);
  const m = Math.floor((t % 3600) / 60);
  const ss = String(t % 60).padStart(2, '0');
  return h ? `${h}:${String(m).padStart(2, '0')}:${ss}` : `${m}:${ss}`;
}

/** The playback speeds offered, in order; 1 is the default. */
export const SPEEDS = [0.75, 1, 1.25, 1.5, 2] as const;

/** The speed after `r` in the cycle (wraps). */
export function nextSpeed(r: number): number {
  const i = SPEEDS.findIndex((s) => Math.abs(s - r) < 1e-6);
  return SPEEDS[(i + 1) % SPEEDS.length];
}
