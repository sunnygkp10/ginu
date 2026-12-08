import { describe, expect, test } from 'vitest';
import { mermaidThemeVariables, stripDiagramColours } from './mermaidTheme';

describe('stripDiagramColours', () => {
  test('removes an init directive that would pick its own theme', () => {
    const out = stripDiagramColours("%%{init: {'theme':'dark', 'themeVariables': {'primaryColor':'black'}}}%%\nflowchart LR\n A-->B");
    expect(out).not.toMatch(/init|theme|primaryColor/);
    expect(out).toContain('flowchart LR');
    expect(out).toContain('A-->B');
  });

  test('removes a multi-line directive', () => {
    const out = stripDiagramColours("%%{\n  init: {'theme': 'forest'}\n}%%\ngraph TD\n A-->B");
    expect(out).not.toMatch(/forest|%%/);
  });

  test('removes style, linkStyle and classDef statements, keeps the graph', () => {
    const out = stripDiagramColours([
      'flowchart LR', ' A-->B', ' style A fill:black,color:white', ' linkStyle 0 stroke:red',
      ' classDef x fill:black', ' class B x',
    ].join('\n'));
    expect(out).not.toMatch(/fill|stroke|classDef/);
    expect(out).toContain('A-->B');
  });

  test('a label that merely starts with the word style survives', () => {
    expect(stripDiagramColours('flowchart LR\n A["style guide"]-->B')).toContain('style guide');
  });

  test('a sequence rect colour is replaced with the theme colour', () => {
    const out = stripDiagramColours('sequenceDiagram\n rect ' + ['rg', 'b(191, 223, 255)'].join('') + '\n A->>B: hi\n end', 'sunken-token');
    expect(out).toContain('rect sunken-token');
    expect(out).not.toContain('191');
  });

  test('plain source is untouched', () => {
    const src = 'sequenceDiagram\n  Alice->>Bob: Hi';
    expect(stripDiagramColours(src)).toBe(src);
  });
});

describe('mermaidThemeVariables', () => {
  const palette: Record<string, string> = {
    '--bg-sheet': 'ground', '--bg-raised': 'surface', '--bg-sunken': 'pit',
    '--fg': 'ink', '--fg-muted': 'ink-soft', '--line': 'edge',
  };
  const read = (n: string) => palette[n] ?? '';

  test('every colour comes from the palette that was read', () => {
    const v = mermaidThemeVariables(read, 'dark-iris');
    expect(v.primaryColor).toBe('surface');
    expect(v.primaryTextColor).toBe('ink');
    expect(v.noteBkgColor).toBe('pit');
    expect(v.signalColor).toBe('ink-soft');
  });

  test('darkMode follows the palette, so derived colours land on the right side', () => {
    expect(mermaidThemeVariables(read, 'dark-iris').darkMode).toBe(true);
    expect(mermaidThemeVariables(read, 'light-iris').darkMode).toBe(false);
  });

  test('labels use the body face, not a code face', () => {
    expect(mermaidThemeVariables(read, 'dark-iris').fontFamily).not.toMatch(/mono/i);
  });
});
