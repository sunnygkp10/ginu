/**
 * A recorded explainer played as a video: a fixed 16:9 stage that shows one
 * scene at a time, a player bar, captions and a chapter list.
 *
 * WHY THE BROWSER PLAYS THE SOUND. The Mac's recording player feeds the
 * speech pipeline a sentence at a time and publishes where it is; the
 * picture could only ever chase that report, and it has no speed control.
 * Here the recording's own audio file plays in an <audio> element and that
 * element's time is the only clock: the scene, its builds, the caption and
 * the seek bar are all read off it (`sceneDoc.ts`), so a seek, a chapter
 * jump or a speed change moves sound and picture together by construction.
 * The Mac is kept in the loop with `page.watch`: while this plays, its own
 * playback steps aside, and each sentence voiced here is filed as possible
 * echo, so its ears do not take the recording for the user. When Ginu starts
 * answering something live, the video pauses and carries on by itself a
 * moment after Ginu goes quiet. If Ginu itself is playing this recording
 * through the Mac (asked by voice), the stage follows the Mac's clock
 * instead, and any press here takes over in the browser from that point.
 *
 * Keys, while focus is anywhere in the player (registered actions, so
 * Settings › Shortcuts can rebind them): Space play/pause, Shift+← →
 * chapter, F full screen, C captions. The seek bar's own ← → step 5 s.
 */

import { useCallback, useEffect, useRef, useState } from 'react';
import type { ReactNode } from 'react';
import {
  Captions as CaptionsIcon, Maximize, Minimize, Pause, Play, RotateCcw, SkipBack, SkipForward,
} from 'lucide-react';
import { ICON } from '../../components/icons';
import { connection } from '../../connection/connection';
import { withKey } from '../../connection/launchKey';
import { useAction } from '../../keys/useAction';
import { useLive } from '../../store/live';
import { useCaptionsPref } from '../Captions';
import { nextChapterStart, previousChapterStart } from '../Player';
import { SeekBar, chapterAt } from '../SeekBar';
import { usePlayer } from '../usePlayer';
import { usePlayerTime } from '../usePlayerTime';
import { STAGE_H, STAGE_W, Stage } from './Stage';
import { captionAt, clock, nextSpeed, sentenceIndexAt } from './sceneDoc';
import type { SceneDoc } from './sceneDoc';
import { useMediaClock } from './useMediaClock';
import './video.css';

/** Ginu speaking this long after a play is the tail of whatever was cut,
 *  not a new answer, and does not pause the video. */
export const SETTLE_MS = 1500;
/** The video carries on this long after Ginu goes quiet. */
export const CARRY_ON_MS = 1200;
export const SKIP_S = 5;

interface FsDoc { fullscreenElement?: Element | null; webkitFullscreenElement?: Element | null;
  exitFullscreen?: () => Promise<void>; webkitExitFullscreen?: () => void }
interface FsEl { requestFullscreen?: () => Promise<void>; webkitRequestFullscreen?: () => void }

function fullscreenElement(): Element | null {
  const d = document as unknown as FsDoc;
  return d.fullscreenElement ?? d.webkitFullscreenElement ?? null;
}

function Btn({ label, onClick, disabled, pressed, children, testid }: {
  label: string; onClick: () => void; disabled?: boolean; pressed?: boolean; children: ReactNode; testid: string;
}) {
  return (
    <button type="button" className="vp-btn vori-tap-min" aria-label={label} title={label}
      aria-pressed={pressed} data-testid={testid} disabled={disabled} onClick={onClick}>
      {children}
    </button>
  );
}

function CaptionLine({ text, said }: { text: string; said: number }) {
  return (
    <div className="vp-captions text-subhead" data-testid="vp-caption-line" aria-live="off">
      <span className="vp-said">{text.slice(0, said)}</span>
      <span className="vp-unsaid">{text.slice(said)}</span>
    </div>
  );
}

export function VideoPlayer({ doc, pageId, version, title }: {
  doc: SceneDoc; pageId: string; version: number; title?: string;
}) {
  const root = useRef<HTMLDivElement>(null);
  const fit = useRef<HTMLDivElement>(null);
  const audio = useRef<HTMLAudioElement>(null);
  const [media, ctl] = useMediaClock(audio, doc.duration);
  const [started, setStarted] = useState(false);
  const [captions, setCaptions] = useCaptionsPref();
  const [full, setFull] = useState(false);
  const [box, setBox] = useState<{ w: number; h: number }>({ w: STAGE_W, h: STAGE_H });
  const [interrupted, setInterrupted] = useState(false);
  const playedAt = useRef(0);

  // Ginu playing this very recording through the Mac: the stage follows it
  const slot = usePlayer();
  const macPlaying = Boolean(slot && slot.id === pageId && slot.state === 'playing');
  const macT = usePlayerTime(slot?.duration);
  const following = macPlaying && !media.playing;
  const t = following && macT != null ? macT : media.t;

  // ---- size: the stage is a picture scaled to fit its box ---------------
  useEffect(() => {
    const el = fit.current;
    if (!el || typeof ResizeObserver === 'undefined') return undefined;
    const ro = new ResizeObserver(([e]) => {
      const r = e.contentRect;
      if (r.width > 0) setBox({ w: r.width, h: r.height });
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  useEffect(() => {
    const on = () => setFull(fullscreenElement() === root.current && root.current != null);
    document.addEventListener('fullscreenchange', on);
    document.addEventListener('webkitfullscreenchange', on);
    return () => {
      document.removeEventListener('fullscreenchange', on);
      document.removeEventListener('webkitfullscreenchange', on);
    };
  }, []);
  const stageW = full ? Math.min(box.w, (box.h * STAGE_W) / STAGE_H) : box.w;
  const scale = stageW / STAGE_W;

  // ---- transport ---------------------------------------------------------
  const play = useCallback(async (from?: number) => {
    setInterrupted(false);
    if (from != null) ctl.seek(from);
    else if (media.ended) ctl.seek(0);
    else if (following && macT != null) ctl.seek(macT);    // take over from the Mac
    playedAt.current = performance.now();
    setStarted(true);
    const ok = await ctl.play();
    if (!ok) setStarted(from != null || media.t > 0);
  }, [ctl, media.ended, media.t, following, macT]);
  const pause = useCallback(() => { setInterrupted(false); ctl.pause(); }, [ctl]);
  const toggle = useCallback(() => { if (media.playing) pause(); else void play(); }, [media.playing, pause, play]);
  /** A jump keeps playing if it was playing; from the overlay it starts. */
  const jump = useCallback((to: number, start = false) => {
    if (media.playing || start || following) void play(to);
    else { ctl.seek(to); setStarted(true); }
  }, [media.playing, following, play, ctl]);
  const prevCh = () => jump(previousChapterStart(doc.chapters, t));
  const next = nextChapterStart(doc.chapters, t);
  const nextCh = () => { if (next != null) jump(next); };
  const toggleFull = useCallback(() => {
    const el = root.current as (HTMLDivElement & FsEl) | null;
    if (!el) return;
    const d = document as unknown as FsDoc;
    if (fullscreenElement() === el) {
      if (d.exitFullscreen) void d.exitFullscreen().catch(() => undefined);
      else d.webkitExitFullscreen?.();
    } else if (el.requestFullscreen) {
      void el.requestFullscreen().catch(() => undefined);
    } else {
      el.webkitRequestFullscreen?.();
    }
    el.focus();
  }, []);

  // ---- the Mac: step aside, and hear the narration as echo ----------------
  const sentence = media.playing ? sentenceIndexAt(doc, media.t) : -1;
  useEffect(() => {
    const say = sentence >= 0 ? doc.captions[sentence]?.text : undefined;
    connection.act('page.watch', { id: pageId, playing: media.playing, ...(say ? { say } : {}) });
  }, [media.playing, sentence, doc, pageId]);

  // ---- Ginu answering live pauses the video; it carries on after ---------
  const speaking = useLive((s) => s.level?.activity === 'speaking');
  useEffect(() => {
    if (speaking && media.playing && performance.now() - playedAt.current > SETTLE_MS) {
      ctl.pause();
      setInterrupted(true);
    }
  }, [speaking]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (!interrupted || speaking) return undefined;
    const id = setTimeout(() => { void play(); }, CARRY_ON_MS);
    return () => clearTimeout(id);
  }, [interrupted, speaking, play]);

  // ---- keys: registered actions (src/keys), live while focus is inside ----
  const inside = { within: () => root.current };
  useAction('player.play-pause', () => { toggle(); }, inside);
  useAction('player.previous-chapter', () => { prevCh(); }, inside);
  useAction('player.next-chapter', () => { nextCh(); }, inside);
  useAction('player.fullscreen', () => { toggleFull(); }, inside);
  useAction('player.captions', () => { setCaptions(!captions); }, inside);

  const cap = captions ? captionAt(doc, t) : null;
  const current = chapterAt(doc.chapters, t);
  const showOverlay = !started && !following && media.t === 0;
  const state = following ? 'following' : interrupted ? 'interrupted' : media.playing ? 'playing'
    : media.ended ? 'ended' : started ? 'paused' : 'idle';

  return (
    <div ref={root} className="vp-root" tabIndex={-1} data-testid="vp-root" data-state={state}
      data-fullscreen={full ? 'true' : undefined} data-key-scope="player" aria-label={title ? `${title}, video` : 'Recorded explainer'}>
      <div ref={fit} className="vp-fit">
        <div className="vp-screen" data-testid="vp-screen"
          style={{ width: `${stageW}px`, height: `${(stageW * STAGE_H) / STAGE_W}px` }}
          onClick={(e) => {
            if (e.target === e.currentTarget || (e.target as Element).closest('.vp-stage')) { toggle(); root.current?.focus(); }
          }}>
          <Stage doc={doc} t={t} scale={scale} />
          {cap && !showOverlay ? <CaptionLine text={cap.text} said={cap.said} /> : null}
          {showOverlay || media.ended ? (
            <button type="button" className="vp-overlay" data-testid="vp-big-play"
              aria-label={media.ended ? 'Replay' : 'Play'}
              onClick={(e) => { e.stopPropagation(); void play(media.ended ? 0 : undefined); root.current?.focus(); }}>
              <span className="vp-big-play">
                {media.ended ? <RotateCcw size={36} aria-hidden /> : <Play size={40} aria-hidden />}
              </span>
              <span className="vp-note text-body">
                {clock(doc.duration)} · {doc.chapters.length} chapters · {doc.scenes.length} scenes
              </span>
            </button>
          ) : null}
        </div>
      </div>
      <SeekBar t={t} duration={doc.duration} chapters={doc.chapters} step={SKIP_S}
        onSeek={(to) => jump(to)} />
      <div className="vp-bar-row text-body" role="group" aria-label="Player controls">
        <Btn label={media.playing ? 'Pause' : media.ended ? 'Replay' : 'Play'} testid="vp-toggle" onClick={toggle}>
          {media.playing ? <Pause size={ICON.nav} aria-hidden /> : <Play size={ICON.nav} aria-hidden />}
        </Btn>
        <Btn label="Previous chapter" testid="vp-prev" onClick={prevCh} disabled={!doc.chapters.length}>
          <SkipBack size={ICON.nav} aria-hidden />
        </Btn>
        <Btn label="Next chapter" testid="vp-next" onClick={nextCh} disabled={next == null}>
          <SkipForward size={ICON.nav} aria-hidden />
        </Btn>
        <span className="vp-readout" data-testid="vp-readout">{clock(t)} / {clock(doc.duration)}</span>
        <span className="vp-spacer" />
        <Btn label={`Speed ${media.rate}×, change to ${nextSpeed(media.rate)}×`} testid="vp-speed"
          onClick={() => ctl.setRate(nextSpeed(media.rate))}>
          <span className="text-body" style={{ fontVariantNumeric: 'tabular-nums' }}>{media.rate}×</span>
        </Btn>
        <Btn label="Captions" testid="vp-captions" pressed={captions} onClick={() => setCaptions(!captions)}>
          <CaptionsIcon size={ICON.nav} aria-hidden />
        </Btn>
        <Btn label={full ? 'Exit full screen' : 'Full screen'} testid="vp-fullscreen" onClick={toggleFull}>
          {full ? <Minimize size={ICON.nav} aria-hidden /> : <Maximize size={ICON.nav} aria-hidden />}
        </Btn>
      </div>
      {interrupted ? <p className="vp-hint text-body" data-testid="vp-hint">Ginu is answering — the video carries on after.</p> : null}
      {following ? <p className="vp-hint text-body" data-testid="vp-hint">Playing through the Mac. Press play to watch it here.</p> : null}
      {media.failed ? <p className="vp-hint text-body" data-testid="vp-hint">The recording's audio could not be loaded.</p> : null}
      <ol className="vp-chapters" aria-label="Chapters">
        {doc.chapters.map((c, k) => (
          <li key={c.id}>
            <button type="button" className="vp-chapter text-body" data-testid={`vp-chapter-${c.id}`}
              aria-current={current?.id === c.id ? 'true' : undefined}
              onClick={() => jump(c.start, true)}>
              <span className="vp-chapter-n">{k + 1}</span>
              <span>{c.title}</span>
              <span className="vp-chapter-t">{clock(c.start)}</span>
            </button>
          </li>
        ))}
      </ol>
      <audio ref={audio} src={withKey(`/page/${pageId}/${version}/audio`)} preload="metadata" data-testid="vp-audio" />
    </div>
  );
}

export default VideoPlayer;
