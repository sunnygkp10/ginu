import { Presence } from '../../components/Presence';
import { useId, useState } from 'react';
import MarkdownView from '../../scratchpad/MarkdownView';
import { Prose } from './Doc';

/** A preview is not a summary. The original markdown is rendered in full
 * inside native details, so browser find can reveal it without a click. */
export function ProjectBrief({ text }: { text: string }) {
  const [expanded, setExpanded] = useState(false);
  const id = useId();
  const words = text.trim().split(/\s+/).filter(Boolean);
  const long = words.length > 90;
  const references = /\b[\w./-]+\.(?:md|tsx?|py|jsx?|css):\d+\b/.test(text);
  if (!text.trim() || text.trim() === '_problem statement not written yet_') {
    return <Prose><p>What needs to change, and why? Write a short problem statement to give this project a starting point.</p></Prose>;
  }
  return <div className="flex flex-col gap-lg">
    {long ? <>
      {!expanded && <div aria-labelledby={`${id}-label`}>
        <p id={`${id}-label`} className="mb-md text-label text-fg-muted">Opening excerpt · {words.length} words in full</p>
        <div className="work-brief-preview" ref={(node) => { if (node) node.inert = true; }} aria-hidden="true"><Prose><MarkdownView text={text} /></Prose></div>
      </div>}
      <details className="vori-disclosure" onToggle={(e) => setExpanded(e.currentTarget.open)}>
        <summary className="vori-tap-min w-fit cursor-pointer py-md text-body text-fg underline underline-offset-4">{expanded ? 'Collapse full brief' : 'Read full brief'}</summary>
        <div className="pt-lg"><Prose><MarkdownView text={text} /></Prose></div>
      </details>
    </> : <Prose><MarkdownView text={text} /></Prose>}
    <Presence>{references && <p className="max-w-prose text-body text-fg-muted">This brief includes file-and-line references. Consider keeping implementation decisions in design.md and the intent here. Nothing has been moved.</p>}</Presence>
  </div>;
}
