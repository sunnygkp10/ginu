/**
 * The `image` scratchpad component: three layouts, no free arrangement.
 *
 *   single   one image, fit to the pane, plus a caption
 *   grid     N tiles with a caption under each
 *   compare  before/after with labels: side by side on desktop, a drag
 *            slider over ONE frame when the pane is narrow
 *
 * Grid images that share a `group` key are a pair/group: one joined card in
 * the grid, and full screen opens the whole group side by side, wherever
 * inside it the tap landed. Full screen steps through the push in order, one
 * image or one group at a time.
 *
 * Any individual image opens in the full-screen zoom view (ImageZoom) on a
 * click or tap — single, each grid tile, each side of a side-by-side compare.
 * The slider stays a slider: its drag belongs to the slider, so on a phone each
 * label chip is the control that opens that side full screen.
 *
 * The component carries store ids and sizes only (vori/scratch_images.py) —
 * never a path; where the pixels come from is imageSource.ts.
 */

import { useRef, useState } from 'react';
import { Skeleton } from '../components/SurfaceSkeleton';
import { Link2 } from 'lucide-react';
import type { KeyboardEvent, PointerEvent } from 'react';
import type { Component } from 'vori-types';
import { ImageZoom } from './ImageZoom';
import { useImageSrc } from './imageSource';
import type { Img } from './imageSource';
import { ICON } from '../components/icons'

const ID_RE = /^[0-9a-f]{32}$/;
const LAYOUTS = ['single', 'grid', 'compare'];

/** Only well-formed entries survive; an id that is not 32 hex is never put
 *  in a URL or a query, whatever the payload said. */
function readImages(obj: Component): Img[] {
  const raw = Array.isArray(obj.images) ? obj.images : [];
  const out: Img[] = [];
  for (const r of raw) {
    if (!r || typeof r !== 'object') continue;
    const e = r as Record<string, unknown>;
    if (typeof e.id !== 'string' || !ID_RE.test(e.id)) continue;
    const num = (v: unknown) => (typeof v === 'number' && v > 0 ? v : 4);
    out.push({
      id: e.id, w: num(e.w), h: num(e.h),
      caption: typeof e.caption === 'string' ? e.caption : undefined,
      label: typeof e.label === 'string' ? e.label : undefined,
      group: typeof e.group === 'string' && e.group ? e.group : undefined,
    });
  }
  return out;
}

/** The push as full-screen steps: each unit is one image, or the members of
 *  one group (placed where its first member is). A group key with a single
 *  member is not a group. */
export function toUnits(images: Img[]): Img[][] {
  const count = new Map<string, number>();
  for (const im of images) if (im.group) count.set(im.group, (count.get(im.group) ?? 0) + 1);
  const units: Img[][] = [];
  const at = new Map<string, number>();
  for (const im of images) {
    if (im.group && (count.get(im.group) ?? 0) > 1) {
      const u = at.get(im.group);
      if (u === undefined) { at.set(im.group, units.length); units.push([im]); } else units[u].push(im);
    } else units.push([im]);
  }
  return units;
}

// -- one picture ---------------------------------------------------------------

function Pic({ img, className = '', fit = 'contain' }: {
  img: Img;
  className?: string;
  fit?: 'contain' | 'cover';
}) {
  const { src, failed } = useImageSrc(img.id);
  const [broken, setBroken] = useState(false);
  const alt = img.caption ?? img.label ?? '';
  if (failed || broken) {
    return (
      <div className={`flex items-center justify-center bg-sunken p-md text-center text-label text-fg-faint ${className}`}
           style={{ aspectRatio: `${img.w} / ${img.h}` }} role="img" aria-label={alt || 'image unavailable'}>
        image unavailable
      </div>
    );
  }
  if (!src) {
    return <Skeleton className={className} style={{ aspectRatio: `${img.w} / ${img.h}` }} />;
  }
  return (
    <img
      src={src} alt={alt} width={img.w} height={img.h} draggable={false}
      loading="lazy" decoding="async" onError={() => setBroken(true)}
      className={`${fit === 'cover' ? 'object-cover' : 'object-contain'} ${className}`}
    />
  );
}

function Caption({ text }: { text?: string }) {
  return text ? <figcaption className="text-body text-fg-muted">{text}</figcaption> : null;
}

// -- single --------------------------------------------------------------------

function Single({ img }: { img: Img }) {
  const [open, setOpen] = useState(false);
  return (
    <figure className="flex flex-col gap-sm">
      <div className="overflow-hidden rounded-md border border-edge bg-sunken">
        <button
          type="button" onClick={() => setOpen(true)}
          aria-label="open full screen to zoom" className="mx-auto block cursor-zoom-in"
        >
          <Pic img={img} className="mx-auto h-auto max-h-[70vh] max-w-full" />
        </button>
      </div>
      <Caption text={img.caption} />
      {open && <ImageZoom units={[[img]]} onClose={() => setOpen(false)} />}
    </figure>
  );
}

// -- grid ----------------------------------------------------------------------

function Tile({ img, label, onOpen }: { img: Img; label: string; onOpen: () => void }) {
  return (
    <figure className="flex min-w-0 flex-col gap-2xs">
      <button
        type="button" onClick={onOpen} aria-label={`open ${label} full screen`}
        className="cursor-zoom-in overflow-hidden rounded-md bg-sunken transition hover:opacity-90"
      >
        <Pic img={img} fit="cover" className="aspect-[4/3] h-full w-full" />
      </button>
      {img.caption && <figcaption className="line-clamp-2 text-label text-fg-muted">{img.caption}</figcaption>}
    </figure>
  );
}

function Grid({ images }: { images: Img[] }) {
  const units = toUnits(images);
  const [open, setOpen] = useState<number | null>(null);
  let n = 0; // running image number, for tiles with no caption
  return (
    <>
      <div className="grid grid-flow-dense grid-cols-2 gap-md md:grid-cols-3">
        {units.map((unit, u) => {
          const tiles = unit.map((img) => {
            n += 1;
            return <Tile key={img.id + n} img={img} label={img.caption ?? `image ${n}`} onOpen={() => setOpen(u)} />;
          });
          if (unit.length === 1) return tiles[0];
          return (
            <div
              key={`g${u}`} role="group" aria-label={`group ${unit[0].group}`} data-testid="image-group"
              className={`col-span-2 flex flex-col gap-sm rounded-md border border-edge bg-raised p-sm ${unit.length > 2 ? 'md:col-span-3' : ''}`}
            >
              <div className="flex items-center gap-2xs text-label uppercase text-fg-faint">
                <Link2 size={ICON.micro} aria-hidden /> <span className="truncate">{unit[0].group}</span>
              </div>
              <div className={`grid gap-sm ${unit.length === 2 ? 'grid-cols-2' : unit.length === 3 ? 'grid-cols-3' : 'grid-cols-2 md:grid-cols-4'}`}>
                {tiles}
              </div>
            </div>
          );
        })}
      </div>
      {open !== null && <ImageZoom units={units} start={open} onClose={() => setOpen(null)} />}
    </>
  );
}

// -- compare -------------------------------------------------------------------

/** Both pictures sit in one frame shape — the "before" picture's aspect,
 *  held between 1:2 and 2:1 — and are letterboxed inside it, so images of
 *  different sizes line up rather than stretching or jumping. */
function frameAspect(a: Img): string {
  const r = Math.min(2, Math.max(0.5, a.w / a.h));
  return String(r);
}

function Chip({ text, side, onOpen }: { text: string; side: 'left' | 'right'; onOpen: () => void }) {
  return (
    <button
      type="button" aria-label={`open ${text} full screen`}
      onClick={onOpen} onPointerDown={(e) => e.stopPropagation()}
      className={`vori-tap-min absolute top-2 ${side === 'left' ? 'left-2' : 'right-2'} rounded-sm bg-bg px-sm py-3xs text-label uppercase text-fg-muted transition hover:text-fg`}
      style={{ opacity: 0.9 }}
    >
      {text}
    </button>
  );
}

function Slider({ before, after }: { before: Img; after: Img }) {
  const [pos, setPos] = useState(50);
  const [open, setOpen] = useState(false);
  const frame = useRef<HTMLDivElement>(null);
  const dragging = useRef(false);
  const moveTo = (clientX: number) => {
    const r = frame.current?.getBoundingClientRect();
    if (!r || r.width === 0) return;
    setPos(Math.min(100, Math.max(0, ((clientX - r.left) / r.width) * 100)));
  };
  const onDown = (e: PointerEvent) => {
    dragging.current = true;
    (e.currentTarget as HTMLElement).setPointerCapture?.(e.pointerId);
    moveTo(e.clientX);
  };
  const onKey = (e: KeyboardEvent) => {
    if (e.key === 'ArrowLeft') setPos((p) => Math.max(0, p - 5));
    else if (e.key === 'ArrowRight') setPos((p) => Math.min(100, p + 5));
    else if (e.key === 'Home') setPos(0);
    else if (e.key === 'End') setPos(100);
    else return;
    e.preventDefault();
  };
  // The zoom view is a SIBLING of the frame, never inside it: React bubbles a
  // portal's events through its parent component, and the frame's drag
  // handlers must not see the zoom view's pointers.
  return (
    <>
    <div
      ref={frame} data-testid="compare-slider"
      onPointerDown={onDown}
      onPointerMove={(e) => dragging.current && moveTo(e.clientX)}
      onPointerUp={() => { dragging.current = false; }}
      onPointerCancel={() => { dragging.current = false; }}
      className="relative w-full select-none overflow-hidden rounded-md border border-edge bg-sunken"
      style={{ aspectRatio: frameAspect(before), touchAction: 'pan-y' }}
    >
      <Pic img={before} className="absolute inset-0 h-full w-full" />
      <div className="absolute inset-0" style={{ clipPath: `inset(0 0 0 ${pos}%)` }}>
        <Pic img={after} className="absolute inset-0 h-full w-full" />
      </div>
      <Chip text={before.label ?? 'before'} side="left" onOpen={() => setOpen(true)} />
      <Chip text={after.label ?? 'after'} side="right" onOpen={() => setOpen(true)} />
      <div
        role="slider" tabIndex={0} aria-label={`${before.label ?? 'before'} / ${after.label ?? 'after'}`}
        aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(pos)} onKeyDown={onKey}
        className="absolute inset-y-0 flex w-11 -translate-x-1/2 cursor-ew-resize items-center justify-center outline-none focus-visible:ring-1 focus-visible:ring-accent"
        style={{ left: `${pos}%` }}
      >
        <div className="h-full w-0.5 bg-fg" />
        <div className="absolute h-6 w-6 rounded-pill border border-fg bg-bg" />
      </div>
    </div>
    {open && <ImageZoom units={[[before, after]]} onClose={() => setOpen(false)} />}
    </>
  );
}

function SideBySide({ before, after }: { before: Img; after: Img }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <div className="grid grid-cols-2 gap-md">
        {[before, after].map((img, i) => (
          <figure key={img.id + i} className="flex min-w-0 flex-col gap-2xs">
            <button
              type="button" onClick={() => setOpen(true)}
              aria-label={`open ${img.label ?? (i === 0 ? 'before' : 'after')} full screen`}
              className="flex cursor-zoom-in items-center justify-center overflow-hidden rounded-md bg-sunken"
              style={{ aspectRatio: frameAspect(before) }}
            >
              <Pic img={img} className="h-full w-full" />
            </button>
            <figcaption className="text-label uppercase text-fg-muted">{img.label ?? (i === 0 ? 'before' : 'after')}</figcaption>
          </figure>
        ))}
      </div>
      {open && <ImageZoom units={[[before, after]]} onClose={() => setOpen(false)} />}
    </>
  );
}

// -- the component ---------------------------------------------------------------

export function ImageView({ obj, narrow = false }: { obj: Component; narrow?: boolean }) {
  const images = readImages(obj);
  const layout = LAYOUTS.includes(String(obj.layout)) ? String(obj.layout) : images.length === 1 ? 'single' : 'grid';
  if (!images.length) throw new Error('image: nothing to show');
  if (layout === 'compare' && images.length >= 2) {
    return narrow ? <Slider before={images[0]} after={images[1]} /> : <SideBySide before={images[0]} after={images[1]} />;
  }
  if (layout === 'single' || images.length === 1) return <Single img={images[0]} />;
  return <Grid images={images} />;
}
