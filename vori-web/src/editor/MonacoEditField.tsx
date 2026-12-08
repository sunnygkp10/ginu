/**
 * Monaco, editable (agentswrite, task 14) — the Agents builder's body
 * field. Distinct from `MonacoPane` (read-only, built for the review
 * surface's decorations and server-driven selection): this is a plain
 * editable document, created once and never rebuilt from the `text` prop
 * — rebuilding on every keystroke would fight the user's own cursor. The
 * editor owns its buffer after creation; `resetKey` is the deliberate
 * escape hatch for a caller that needs to load a different document into
 * the same mounted instance.
 */
import { useEffect, useRef } from 'react';
import type { editor as MonacoEditor } from 'monaco-editor';
import { typeSize } from '../app/type';
import { monacoColors } from './monacoTheme';
import { SYSTEM_DARK_THEME, isLightTheme } from '../themes/catalog';

interface Props {
  text: string;
  onChange: (text: string) => void;
  language?: string;
  resetKey?: string | number;
}

export default function MonacoEditField({ text, onChange, language, resetKey }: Props) {
  const host = useRef<HTMLDivElement>(null);
  const editorRef = useRef<MonacoEditor.IStandaloneCodeEditor | null>(null);
  const onChangeRef = useRef(onChange);
  onChangeRef.current = onChange;

  useEffect(() => {
    let disposed = false;
    (async () => {
      const monaco = await import('monaco-editor/esm/vs/editor/editor.api');
      if (disposed || !host.current) return;
      const css = getComputedStyle(document.documentElement);
      const v = (name: string) => css.getPropertyValue(name).trim();
      const lightTheme = isLightTheme(
        document.documentElement.dataset.theme ?? SYSTEM_DARK_THEME);
      monaco.editor.defineTheme('vori', {
        base: lightTheme ? 'vs' : 'vs-dark',
        inherit: true,
        rules: [],
        colors: monacoColors(v),
      });
      const ed = monaco.editor.create(host.current, {
        value: text,
        language: language ?? 'markdown',
        theme: 'vori',
        minimap: { enabled: false },
        fontFamily: 'IBM Plex Mono, monospace',
        fontSize: typeSize('body'),
        lineNumbers: 'on',
        scrollBeyondLastLine: false,
        automaticLayout: true,
        wordWrap: 'on',
      });
      ed.onDidChangeModelContent(() => onChangeRef.current(ed.getValue()));
      editorRef.current = ed;
    })();
    return () => {
      disposed = true;
      editorRef.current?.dispose();
      editorRef.current = null;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [language, resetKey]);

  return <div ref={host} className="h-full min-h-40 w-full" />;
}
