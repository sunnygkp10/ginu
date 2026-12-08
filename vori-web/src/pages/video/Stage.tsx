/**
 * The stage: one scene of a scene cut, drawn at time `t`. Pure in `t` —
 * which scene, and which of its builds are in, are both read off the time
 * every render (`sceneDoc.ts`), so whatever moved the time (playing, a
 * seek, a chapter jump, a speed change) the picture is simply recomputed.
 *
 * A scene is keyed by its id, so a new one mounts fresh and plays its
 * entrance once; builds already past when it mounts appear without
 * animating (a CSS transition does not run on first paint), and the ones
 * still to come fade up as the narration reaches them.
 */

import { Fragment } from 'react';
import { ArrowRight } from 'lucide-react';
import { ICON } from '../../components/icons';
import { isBuilt, sceneIndexAt } from './sceneDoc';
import type { Scene, SceneDoc, SceneItem, ScenePart } from './sceneDoc';

/** The stage's logical size; it is scaled as a picture to fit its box. */
export const STAGE_W = 720;
export const STAGE_H = 405;

const built = (at: number, t: number) => (isBuilt(at, t) ? 'true' : 'false');

function Label({ item }: { item: SceneItem }) {
  return (
    <>
      <span className="vp-label text-subhead">{item.label}</span>
      {item.note ? <span className="vp-note text-body">{item.note}</span> : null}
    </>
  );
}

function Part({ part, t }: { part: ScenePart; t: number }) {
  const items = part.items ?? [];
  const body = (() => {
    switch (part.kind) {
      case 'layers':
        return (
          <div className="vp-layers">
            {items.map((it, k) => (
              <div key={k} className="vp-build vp-box" data-built={built(it.t, t)}
                data-focus={part.focus === k ? 'true' : undefined}>
                <Label item={it} />
              </div>
            ))}
          </div>
        );
      case 'flow':
        return (
          <div className="vp-flow">
            {items.map((it, k) => (
              <div key={k} className="vp-build vp-flow-step" data-built={built(it.t, t)}>
                {k > 0 ? <ArrowRight className="vp-arrow" size={ICON.nav} aria-hidden /> : null}
                <div className="vp-box" data-focus={part.focus === k ? 'true' : undefined}>
                  <Label item={it} />
                </div>
              </div>
            ))}
          </div>
        );
      case 'bars': {
        const max = Math.max(...items.map((it) => Number(it.value) || 0), 1e-9);
        return (
          <div className="vp-bars">
            {items.map((it, k) => {
              const w = Math.max((Number(it.value) || 0) / max, 0.02);
              return (
                <div key={k} className="vp-build vp-bar" data-built={built(it.t, t)}>
                  <div className="flex flex-col">
                    <span className="vp-label text-body">{it.label}</span>
                    {it.note ? <span className="vp-note text-body">{it.note}</span> : null}
                  </div>
                  <div className="vp-track">
                    <div className="vp-fill" style={{ width: `${w * 100}%` }} />
                    <span className="vp-value text-body" style={w > 0.75 ? { right: `${(1 - w) * 100}%` } : { left: `${w * 100}%` }}
                      data-inside={w > 0.75 ? 'true' : undefined}>
                      {it.text ?? `${it.value}${part.unit ? ` ${part.unit}` : ''}`}
                    </span>
                  </div>
                </div>
              );
            })}
          </div>
        );
      }
      case 'stats':
        return (
          <div className="vp-stats">
            {items.map((it, k) => (
              <div key={k} className="vp-build vp-stat" data-built={built(it.t, t)}>
                <span className="vp-stat-value text-display">{String(it.value ?? '')}</span>
                <span className="vp-note text-body">{it.label}</span>
              </div>
            ))}
          </div>
        );
      case 'compare':
        return (
          <div className="vp-compare">
            {items.map((col, k) => (
              <div key={k} className="vp-build vp-box" data-built={built(col.t, t)}>
                <span className="vp-label text-subhead">{col.label}</span>
                <ul className="vp-points">
                  {(col.lines ?? []).map((ln, j) => (
                    <li key={j} className="vp-build text-body" data-built={built(ln.t, t)}>{ln.label}</li>
                  ))}
                </ul>
              </div>
            ))}
          </div>
        );
      case 'points':
        return (
          <ul className="vp-points">
            {items.map((it, k) => (
              <li key={k} className="vp-build text-subhead" data-built={built(it.t, t)}>
                <span>{it.label}{it.note ? <span className="vp-note"> · {it.note}</span> : null}</span>
              </li>
            ))}
          </ul>
        );
      case 'segments':
        return (
          <div className="vp-segments">
            {items.map((it, k) => (
              <div key={k} className="vp-build vp-box" data-built={built(it.t, t)}
                style={{ flex: `${it.weight ?? 1} 1 0` }}>
                <Label item={it} />
              </div>
            ))}
          </div>
        );
      case 'code':
        return (
          <pre className="vp-code">
            {items.map((it, k) => (
              <code key={k} className="vp-build font-mono text-body" data-built={built(it.t, t)}>{it.label}</code>
            ))}
          </pre>
        );
      case 'note':
        return <p className="vp-note-line text-subhead">{part.text}</p>;
      default:
        return null;
    }
  })();
  return (
    <div className="vp-build flex flex-col gap-xs" data-built={built(part.t, t)} data-part={part.kind}>
      {part.caption ? <span className="vp-caption text-label uppercase">{part.caption}</span> : null}
      {body}
    </div>
  );
}

export function SceneView({ scene, t }: { scene: Scene; t: number }) {
  return (
    <section className="vp-scene" data-scene={scene.id} aria-label={scene.headline}>
      {scene.kicker ? <span className="vp-kicker text-label uppercase">{scene.kicker}</span> : null}
      <h3 className="vp-headline text-display" data-h="">{scene.headline}</h3>
      <div className="vp-parts">
        {scene.parts.map((p, k) => <Fragment key={k}><Part part={p} t={t} /></Fragment>)}
      </div>
    </section>
  );
}

/** Exactly one scene: the one holding `t`. */
export function Stage({ doc, t, scale }: { doc: SceneDoc; t: number; scale: number }) {
  const scene = doc.scenes[sceneIndexAt(doc, t)];
  return (
    <div className="vp-stage" data-testid="vp-stage" style={{ transform: `scale(${scale})` }}>
      <SceneView key={scene.id} scene={scene} t={t} />
    </div>
  );
}
