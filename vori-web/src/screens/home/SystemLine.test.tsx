import { render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { editorUri } from '../../app/editorLinks';
import { useView } from '../../store/view';
import { SystemLine } from './SystemLine';

let desktop = true;
vi.mock('../../app/useBreakpoint', () => ({ useIsDesktop: () => desktop }));

const edit = { text: 'edited parse.ts', path: '/Users/me/my proj/src/parse.ts', line: 42 };

beforeEach(() => { desktop = true; useView.setState({ editor: 'none' }); });

describe('editorUri', () => {
  it.each([
    ['vscode', 'vscode://file/Users/me/my%20proj/src/parse.ts:42'],
    ['insiders', 'vscode-insiders://file/Users/me/my%20proj/src/parse.ts:42'],
    ['cursor', 'cursor://file/Users/me/my%20proj/src/parse.ts:42'],
  ] as const)('%s', (editor, want) => {
    expect(editorUri(editor, edit.path, edit.line)).toBe(want);
  });

  it('is null for none, no path and a relative path', () => {
    expect(editorUri('none', edit.path, 1)).toBeNull();
    expect(editorUri('vscode', undefined, 1)).toBeNull();
    expect(editorUri('vscode', 'src/a.ts', 1)).toBeNull();
  });

  it('opens the file without a line when none is known, and handles Windows paths', () => {
    expect(editorUri('vscode', '/a/b.ts')).toBe('vscode://file/a/b.ts');
    expect(editorUri('vscode', 'C:\\w\\b.ts', 3)).toBe('vscode://file/C:/w/b.ts:3');
  });

  it('refuses a persisted editor it does not know', () => {
    expect(editorUri('evil' as never, '/a/b.ts', 1)).toBeNull();
  });
});

describe('SystemLine', () => {
  it('is plain text with Editor none', () => {
    render(<SystemLine {...edit} />);
    expect(screen.queryByRole('link')).toBeNull();
    expect(screen.getByText('edited parse.ts')).toBeTruthy();
  });

  it.each([
    ['vscode', 'vscode://file/Users/me/my%20proj/src/parse.ts:42'],
    ['insiders', 'vscode-insiders://file/Users/me/my%20proj/src/parse.ts:42'],
    ['cursor', 'cursor://file/Users/me/my%20proj/src/parse.ts:42'],
  ] as const)('links per scheme: %s', (editor, href) => {
    useView.setState({ editor });
    render(<SystemLine {...edit} />);
    expect(screen.getByRole('link').getAttribute('href')).toBe(href);
  });

  it('never links a line with no path', () => {
    useView.setState({ editor: 'vscode' });
    render(<SystemLine text="edited something" />);
    expect(screen.queryByRole('link')).toBeNull();
  });

  it('renders no link on the phone, whatever the editor', () => {
    desktop = false;
    useView.setState({ editor: 'vscode' });
    render(<SystemLine {...edit} />);
    expect(screen.queryByRole('link')).toBeNull();
  });
});
