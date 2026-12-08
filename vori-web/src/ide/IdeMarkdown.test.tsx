import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, test, vi } from 'vitest';
import { setHostForTest, type Host } from '../app/host';
import { IdeMarkdown, safeHref } from './IdeMarkdown';

function fakeHost(over: Partial<Host> = {}): Host {
  return {
    kind: 'vscode', canOpen: true, openPath: vi.fn(), confirmPaths: vi.fn(async () => []),
    ready: vi.fn(), status: vi.fn(), reveal: vi.fn(), focusEditor: vi.fn(), notify: vi.fn(),
    openVori: vi.fn(), openExternal: vi.fn(), subscribe: vi.fn(() => () => {}), ...over,
  };
}
const none = new Map();
afterEach(() => setHostForTest(null));

describe('IdeMarkdown', () => {
  test('renders headings, lists, emphasis, inline code and fenced code as structure, not raw text', () => {
    const { container } = render(<IdeMarkdown confirmed={none} text={[
      '# Title', '', 'Some **bold** and *italic* and `code`.', '', '- one', '- two', '', '1. first', '2. second', '',
      '```ts', 'const a = 1;', '```',
    ].join('\n')} />);
    expect(screen.getByText('Title')).toBeTruthy();
    expect(container.querySelector('strong')?.textContent).toBe('bold');
    expect(container.querySelector('em')?.textContent).toBe('italic');
    expect(container.querySelectorAll('ul > li').length).toBe(2);
    expect(container.querySelectorAll('ol > li').length).toBe(2);
    expect(container.querySelector('pre')?.textContent).toBe('const a = 1;');
    expect(container.textContent).not.toContain('**');
    expect(container.textContent).not.toContain('```');
  });

  test('raw HTML is text, never elements', () => {
    const { container } = render(<IdeMarkdown confirmed={none}
      text={'<img src=x onerror="alert(1)"> and <script>alert(2)</script> <b>hi</b>'} />);
    expect(container.querySelector('img, script, b')).toBeNull();
    expect(container.textContent).toContain('<script>');
  });

  test('a link goes to the host, and the frame never navigates', () => {
    const host = fakeHost();
    setHostForTest(host);
    render(<IdeMarkdown confirmed={none} text="[docs](https://code.visualstudio.com/docs)" />);
    const a = screen.getByRole('link', { name: 'docs' });
    const ev = new MouseEvent('click', { bubbles: true, cancelable: true });
    a.dispatchEvent(ev);
    expect(ev.defaultPrevented).toBe(true);
    expect(host.openExternal).toHaveBeenCalledWith('https://code.visualstudio.com/docs');
  });

  test('javascript:, file: and data: links are not links at all', () => {
    const host = fakeHost();
    setHostForTest(host);
    const { container } = render(<IdeMarkdown confirmed={none}
      text="[a](javascript:alert(1)) [b](file:///etc/passwd) [c](data:text/html,x) [d](vscode://x/y)" />);
    expect(container.querySelector('a')).toBeNull();
    expect(container.textContent).toContain('a');
    expect(host.openExternal).not.toHaveBeenCalled();
  });

  test('an image is not fetched', () => {
    const { container } = render(<IdeMarkdown confirmed={none} text="![logo](https://tracker.example/p.png)" />);
    expect(container.querySelector('img')).toBeNull();
    expect(container.textContent).toContain('[image: logo]');
  });

  test('a confirmed path in inline code still opens the file', () => {
    const host = fakeHost();
    setHostForTest(host);
    render(<IdeMarkdown confirmed={new Map([['src/a.ts', { path: 'src/a.ts', abs: '/w/src/a.ts' }]])}
      text="See `src/a.ts:7`." />);
    fireEvent.click(screen.getByRole('button'));
    expect(host.openPath).toHaveBeenCalledWith('/w/src/a.ts', 7);
  });
});

describe('safeHref', () => {
  test('http, https, mailto only', () => {
    expect(safeHref('https://a.example/x')).toBe('https://a.example/x');
    expect(safeHref('mailto:a@b.example')).toBe('mailto:a@b.example');
    for (const bad of ['javascript:alert(1)', '/rel', '//x.example', 'file:///x', 'https://', '', undefined]) {
      expect(safeHref(bad as string | undefined), String(bad)).toBeNull();
    }
  });
});
