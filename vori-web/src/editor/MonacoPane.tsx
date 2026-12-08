/**
 * Monaco, lazy-loaded (~2 MB — only Review/Memory/Extensions routes pull it,
 * frontend-arch §5.6). Read-only; selection changes are reported to the
 * caller (`review_select`), server-side selection is revealed, and rewritten
 * spans get a fading line highlight (the rewritten-cue from the export).
 */

import { useEffect, useRef } from 'react';
import type { editor as MonacoEditor } from 'monaco-editor';
import { typeSize } from '../app/type';
import { monacoColors } from './monacoTheme';
import { SYSTEM_DARK_THEME, isLightTheme } from '../themes/catalog';
import { usePadScope } from '../scratchpad/padEngage';

export interface LineSpan {
  start: number;
  end: number;
}

interface Props {
  text: string;
  language?: string;
  onSelect?: (startLine: number, endLine: number) => void;
  /** server-side selection anchor — revealed and marked "▏selected" */
  reveal?: LineSpan | null;
  /** freshly rewritten spans — highlighted, fading is the caller's timer */
  marks?: LineSpan[];
  /** the scratchpad's zoom multiplier (padread), 1 = unchanged. Monaco
   *  takes a numeric font size in its own config object and never sees a
   *  stylesheet, so it can't pick up `--pad-zoom` by inheritance the way
   *  the rendered view does — this is `typeSize()`'s other escape hatch
   *  (frontend-arch §5.5.1), reapplied live so zooming never remounts the
   *  editor and loses scroll position or selection. */
  zoom?: number;
}

export default function MonacoPane({ text, language, onSelect, reveal, marks, zoom = 1 }: Props) {
  // Monaco takes literal colours in its own config object rather than a
  // stylesheet, so it can't inherit `data-theme` the way the rendered view
  // does. It reads the token colours off `host` (inside whatever scope the
  // pad wrapped it in) and takes its light/dark base from that same scope —
  // the pad's, via context (padEngage.ts) — never from the document root,
  // and the theme is defined under a name of the scope's own so it cannot
  // overwrite the one MonacoEditField defines for the app's editors.
  const scope = usePadScope();
  const host = useRef<HTMLDivElement>(null);
  const editorRef = useRef<MonacoEditor.IStandaloneCodeEditor | null>(null);
  const decorations = useRef<MonacoEditor.IEditorDecorationsCollection | null>(null);

  useEffect(() => {
    let disposed = false;
    (async () => {
      const monaco = await import('monaco-editor/esm/vs/editor/editor.api');
      if (disposed || !host.current) return;
      const css = getComputedStyle(host.current);
      const v = (name: string) => css.getPropertyValue(name).trim();
      const lightTheme = isLightTheme(
        host.current.closest('[data-theme]')?.getAttribute('data-theme') ?? SYSTEM_DARK_THEME);
      const themeName = scope ? `vori-pad-${scope}` : 'vori-pad';
      monaco.editor.defineTheme(themeName, {
        base: lightTheme ? 'vs' : 'vs-dark',
        inherit: true,
        rules: [],
        colors: monacoColors(v),
      });
      const ed = monaco.editor.create(host.current, {
        value: text,
        language: language ?? 'plaintext',
        theme: themeName,
        readOnly: true,
        minimap: { enabled: false },
        fontFamily: 'IBM Plex Mono, monospace',
        fontSize: typeSize('body') * zoom,
        lineNumbers: 'on',
        scrollBeyondLastLine: false,
        automaticLayout: true,
      });
      if (onSelect) {
        ed.onDidChangeCursorSelection((e) => {
          if (!e.selection.isEmpty()) {
            onSelect(e.selection.startLineNumber, e.selection.endLineNumber);
          }
        });
      }
      editorRef.current = ed;
      decorations.current = ed.createDecorationsCollection();
      applyOverlays();
    })();
    return () => {
      disposed = true;
      decorations.current = null;
      editorRef.current?.dispose();
      editorRef.current = null;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [text, language, onSelect, scope]);

  const applyOverlays = () => {
    const ed = editorRef.current;
    if (!ed || !decorations.current) return;
    const decos: MonacoEditor.IModelDeltaDecoration[] = [];
    for (const m of marks ?? []) {
      decos.push({
        range: { startLineNumber: m.start, startColumn: 1, endLineNumber: m.end, endColumn: 1 },
        options: { isWholeLine: true, className: 'vori-rewritten-line' },
      });
    }
    if (reveal) {
      decos.push({
        range: { startLineNumber: reveal.start, startColumn: 1, endLineNumber: reveal.end, endColumn: 1 },
        options: { isWholeLine: true, linesDecorationsClassName: 'vori-selected-line' },
      });
      ed.revealLinesInCenterIfOutsideViewport(reveal.start, reveal.end);
    }
    decorations.current.set(decos);
  };

  useEffect(() => {
    applyOverlays();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [reveal?.start, reveal?.end, JSON.stringify(marks ?? [])]);

  // Not a dep of the creation effect above: rebuilding the editor on every
  // zoom step would drop scroll position and selection. This just tells
  // the live instance its new size instead.
  useEffect(() => {
    editorRef.current?.updateOptions({ fontSize: typeSize('body') * zoom });
  }, [zoom]);

  return <div ref={host} className="h-full min-h-64 w-full" />;
}
