// Real MarkdownView, unmocked: the user's typed/pasted turn (stamped `markdown`)
// renders through the same renderer as vori's text-mode replies; a spoken
// turn (no stamp) stays the plain run, and raw HTML is never injected.
import { screen } from '@testing-library/react';
import { renderWithProviders as render } from '../../testUtils';
import { beforeEach, describe, expect, test } from 'vitest';
import { useConversation } from '../../store/slices';
import { Conversation } from './Conversation';

function seed(lines: { kind: string; text: string; markdown?: boolean }[]) {
  useConversation.getState().apply(
    { lines, pending: [], speaking: {}, partial: '', turn_active: false, turn_tools: [], turn_count: 0 },
    1,
  );
}

const PASTE =
  '▌ robin  See [the preview](<http://127.0.0.1:8794/preview-v3.html>) and **bold** text\n' +
  '- first\n- second\n\nuse `code` here\n\n```\nlet x = 1\n```';

beforeEach(() => seed([]));

describe('Conversation — user markdown', () => {
  test('a typed turn renders links, bold, lists, inline code and fences', async () => {
    seed([{ kind: 'you', text: PASTE, markdown: true }]);
    const { container } = render(<Conversation />);

    const link = await screen.findByRole('link', { name: 'the preview' });
    expect(link).toHaveAttribute('href', 'http://127.0.0.1:8794/preview-v3.html');
    expect(link).toHaveAttribute('target', '_blank');
    expect(link).toHaveAttribute('rel', expect.stringContaining('noreferrer'));
    expect(container.querySelector('strong')?.textContent).toBe('bold');
    expect(screen.getAllByRole('listitem').map((li) => li.textContent)).toEqual(['first', 'second']);
    expect(container.textContent).toContain('code');
    expect(container.textContent).not.toContain('**');
    expect(container.textContent).not.toContain('](');
    expect(container.querySelector('pre')?.textContent).toContain('let x = 1');
    expect(container.textContent).toContain('▌ robin');
  });

  test('a spoken turn (no stamp) stays plain text', async () => {
    seed([{ kind: 'you', text: '▌ robin  say **this** and - that' }]);
    const { container } = render(<Conversation />);
    expect(await screen.findByText(/say \*\*this\*\* and - that/)).toBeInTheDocument();
    expect(container.querySelector('strong')).toBeNull();
    expect(screen.queryByRole('listitem')).toBeNull();
  });

  test('raw HTML and javascript: links in a typed turn are not live', async () => {
    seed([{
      kind: 'you', markdown: true,
      text: '▌ robin  <img src=x onerror="alert(1)"><script>alert(2)</script> [bad](javascript:alert(3))',
    }]);
    const { container } = render(<Conversation />);
    await screen.findByText(/bad/);
    expect(container.querySelector('img')).toBeNull();
    expect(container.querySelector('script')).toBeNull();
    const bad = screen.queryByRole('link', { name: 'bad' });
    expect(bad?.getAttribute('href') ?? '').not.toMatch(/^javascript:/i);
  });
});
