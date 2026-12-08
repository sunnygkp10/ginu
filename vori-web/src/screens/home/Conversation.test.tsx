/**
 * D2: `header`/`rule`/`mark` get real render branches instead of falling
 * through to the faint catch-all, and the three dead `buildBlocks` paths
 * that only existed because kinds weren't real yet (barge handling, the
 * claude-line header sniff, the interrupted-via-barge computation) are
 * gone. Seeded straight into `useConversation` — no backend, same pattern
 * `RunHistory.test.tsx` uses for its own slice.
 */
import { act, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { renderWithProviders as render } from '../../testUtils';
import { useConversation } from '../../store/slices';
import { usePendingSay } from '../../store/pendingSay';
import { Conversation } from './Conversation';

// Lazy-loaded and heavy (a real react-markdown pass) — stubbed the same way
// Scratchpad.test.tsx stubs it, so these tests exercise the routing (which
// lines take the markdown path, what text they hand it) without paying for
// or asserting on react-markdown's own output.
vi.mock('../../scratchpad/MarkdownView', () => ({
  default: ({ text }: { text: string }) => <div data-testid="markdown-stub">{text}</div>,
}));

function seed(lines: { kind: string; text: string; markdown?: boolean }[]) {
  useConversation.getState().apply(
    { lines, pending: [], speaking: {}, partial: '', turn_active: false, turn_tools: [], turn_count: 0 },
    1,
  );
}

beforeEach(() => {
  seed([]);
});

describe('Conversation — the three new kinds', () => {
  test('a header line renders as the styled turn header, not faint text', () => {
    seed([{ kind: 'header', text: '▌ ◒‿◒ Ginu' }]);
    render(<Conversation />);

    const label = screen.getByText('▌ ◒‿◒ Ginu');
    expect(label.className).toContain('font-semibold');
    // the faint catch-all is what this used to fall back to (system kind) —
    // the real header branch must not use it
    expect(label.closest('div')?.className).not.toContain('text-fg-faint');
  });

  test('a rule line renders as an actual divider, not its literal dashes', () => {
    // the wire rule's dashes are never shown; dividers come from the turns
    seed([{ kind: 'rule', text: '──────────' }, { kind: 'you', text: '▌ you  a' }, { kind: 'header', text: '▌ Ginu' }]);
    render(<Conversation />);

    expect(screen.getAllByRole('separator')).toHaveLength(1);
    expect(screen.queryByText('──────────')).not.toBeInTheDocument();
  });

  test('a mark renders centred and quiet, carrying a time', () => {
    seed([{ kind: 'mark', text: '   ✂ interrupted' }]);
    render(<Conversation />);

    const glyph = screen.getByText('✂ interrupted');
    const row = glyph.closest('div')!;
    expect(row.className).toContain('text-center');
    expect(row.className).toContain('text-fg-faint');
    expect(row.textContent).toMatch(/\d{1,2}:\d{2}/);
  });

  test('an interrupted turn shows the cut as its own mark row, not spliced onto the paragraph', () => {
    seed([
      { kind: 'claude', text: '  The worker finished the token path.' },
      { kind: 'mark', text: '   ✂ interrupted' },
    ]);
    render(<Conversation />);

    const para = screen.getByText('The worker finished the token path.');
    expect(para.textContent).not.toContain('✂');
    expect(screen.getByText('✂ interrupted')).toBeInTheDocument();
  });
});

describe('Conversation — you/claude regression', () => {
  test('a you line still renders through YouGroup, gutter bar and all', () => {
    seed([{ kind: 'you', text: 'how far along is the auth refactor?' }]);
    render(<Conversation />);

    expect(screen.getByText('▌ you')).toBeInTheDocument();
    expect(screen.getByText('how far along is the auth refactor?')).toBeInTheDocument();
  });

  test('consecutive you lines still merge into one turn', () => {
    seed([
      { kind: 'you', text: 'wait,' },
      { kind: 'you', text: 'which tests?' },
    ]);
    render(<Conversation />);

    expect(screen.getAllByText('▌ you').length).toBe(1);
    expect(screen.getByText('wait, which tests?')).toBeInTheDocument();
  });

  test('claude sentences still merge into one paragraph, unchanged', () => {
    seed([
      { kind: 'claude', text: '  The worker finished the token path.' },
      { kind: 'claude', text: '  Two files changed, tests green.' },
    ]);
    render(<Conversation />);

    expect(screen.getByText(
      'The worker finished the token path. Two files changed, tests green.',
    )).toBeInTheDocument();
  });
});

describe('Conversation — links in spoken text', () => {
  test('a you line with a bare URL renders it as a real external link', () => {
    seed([{ kind: 'you', text: 'check https://ginu.ai when you get a chance' }]);
    render(<Conversation />);

    const link = screen.getByRole('link', { name: 'https://ginu.ai' });
    expect(link).toHaveAttribute('href', 'https://ginu.ai');
    expect(link).toHaveAttribute('target', '_blank');
    expect(link).toHaveAttribute('rel', 'noreferrer');
  });

  test('a claude sentence with a bare URL renders it as a real external link too', () => {
    seed([{ kind: 'claude', text: '  See https://ginu.ai/guide for the full walkthrough.' }]);
    render(<Conversation />);

    const link = screen.getByRole('link', { name: 'https://ginu.ai/guide' });
    expect(link).toHaveAttribute('target', '_blank');
    expect(link).toHaveAttribute('rel', 'noreferrer');
    expect(screen.getByText(/for the full walkthrough\.$/)).toBeInTheDocument();
  });

  test('a javascript: URL in spoken text is never linkified', () => {
    seed([{ kind: 'you', text: "don't run javascript:alert(1) on that page" }]);
    render(<Conversation />);

    expect(screen.queryAllByRole('link')).toHaveLength(0);
    expect(screen.getByText(/javascript:alert\(1\)/)).toBeInTheDocument();
  });
});

describe('Conversation — read, not heard: markdown turns', () => {
  test('a claude line flagged markdown renders through the markdown renderer, not the joined spoken paragraph', async () => {
    seed([
      { kind: 'claude', text: '  ## Findings', markdown: true },
      { kind: 'claude', text: '  first item', markdown: true },
    ]);
    render(<Conversation />);

    const stub = await screen.findByTestId('markdown-stub');
    // joined with a newline, not a space — VoriParagraph's join would
    // collapse this into one run-on line and lose the heading
    expect(stub.textContent).toBe('## Findings\nfirst item');
    // The spoken path must not ALSO have rendered. `queryByText` normalises
    // whitespace before matching, so the stub's own '## Findings\nfirst item'
    // matches the joined string too — without ignoring the stub this assertion
    // fails on the very DOM it is meant to accept.
    expect(screen.queryByText('## Findings first item', {
      ignore: '[data-testid="markdown-stub"]',
    })).not.toBeInTheDocument();
  });

  test('a claude line with no markdown flag still uses the spoken sentence-joined paragraph, unchanged', () => {
    seed([
      { kind: 'claude', text: '  The worker finished the token path.' },
      { kind: 'claude', text: '  Two files changed, tests green.' },
    ]);
    render(<Conversation />);

    expect(screen.getByText(
      'The worker finished the token path. Two files changed, tests green.',
    )).toBeInTheDocument();
    expect(screen.queryByTestId('markdown-stub')).not.toBeInTheDocument();
  });

  test('a markdown-flagged run does not merge with an adjacent spoken run', async () => {
    seed([
      { kind: 'claude', text: '  Said aloud.' },
      { kind: 'claude', text: '  ## Read, not heard', markdown: true },
    ]);
    render(<Conversation />);

    expect(screen.getByText('Said aloud.')).toBeInTheDocument();
    const stub = await screen.findByTestId('markdown-stub');
    expect(stub.textContent).toBe('## Read, not heard');
  });
});

describe('Conversation — the loading contract (remote-state-transport design §8.3, build L5)', () => {
  test('version -1 draws the transcript skeleton, never the empty transcript', () => {
    useConversation.getState().apply(
      { lines: [], pending: [], speaking: {}, partial: '', turn_active: false, turn_tools: [], turn_count: 0 },
      -1,
    );
    render(<Conversation />);
    expect(screen.getByRole('status', { name: /loading the conversation/i })).toBeInTheDocument();
  });

  test('a received-but-empty transcript is the real empty state, not the skeleton', () => {
    seed([]);   // beforeEach's own seed, version 1 — spelled out for clarity here
    render(<Conversation />);
    expect(screen.queryByRole('status', { name: /loading the conversation/i })).not.toBeInTheDocument();
  });

  test('a reconnect that drops the version back to -1 swaps real content for the skeleton, not blank', () => {
    seed([{ kind: 'you', text: 'how far along is the auth refactor?' }]);
    render(<Conversation />);
    expect(screen.getByText('how far along is the auth refactor?')).toBeInTheDocument();

    act(() => {
      useConversation.getState().apply(useConversation.getState().data, -1);
    });
    expect(screen.getByRole('status', { name: /loading the conversation/i })).toBeInTheDocument();
    expect(screen.queryByText('how far along is the auth refactor?')).not.toBeInTheDocument();
  });
});

describe('Conversation — the pending chat line (remote-state-transport design §8.4, build L5)', () => {
  afterEach(() => {
    usePendingSay.getState().clear();
  });

  test('renders immediately, styled apart from a committed line, before any patch', () => {
    seed([]);
    act(() => { usePendingSay.getState().start('r-1', 'ship the retry migration'); });
    render(<Conversation />);
    expect(screen.getByText('ship the retry migration')).toBeInTheDocument();
    expect(screen.getByText('· sending')).toBeInTheDocument();
  });

  test('a matching `conversation` append resolves it away — one copy on screen, not two', () => {
    seed([]);
    act(() => { usePendingSay.getState().start('r-1', 'ship the retry migration'); });
    render(<Conversation />);
    expect(screen.getByText('· sending')).toBeInTheDocument();

    act(() => { seed([{ kind: 'you', text: 'ship the retry migration' }]); });
    expect(usePendingSay.getState().pending).toBeNull();
    expect(screen.getAllByText('ship the retry migration').length).toBe(1);
    expect(screen.queryByText('· sending')).not.toBeInTheDocument();
  });

  test('an unrelated append does not resolve a still-outstanding pending line', () => {
    seed([]);
    act(() => { usePendingSay.getState().start('r-1', 'ship the retry migration'); });
    render(<Conversation />);

    act(() => { seed([{ kind: 'you', text: 'something else entirely' }]); });
    expect(usePendingSay.getState().pending?.rid).toBe('r-1');
    expect(screen.getByText('· sending')).toBeInTheDocument();
  });

  test('at the 200-line cap, a matching append (head trimmed) still resolves the echo', () => {
    const CAP = 200;
    const filler = (from: number) =>
      Array.from({ length: CAP }, (_, i) => ({ kind: i % 2 ? 'claude' : 'you', text: `turn ${from + i}` }));
    seed(filler(0));
    act(() => { usePendingSay.getState().start('r-1', 'ship the retry migration'); });
    render(<Conversation />);
    expect(screen.getByText('· sending')).toBeInTheDocument();

    // same length before and after: one line appended, one trimmed off the head
    act(() => { seed([...filler(1).slice(0, CAP - 1), { kind: 'you', text: 'ship the retry migration' }]); });
    expect(usePendingSay.getState().pending).toBeNull();
    expect(screen.queryByText('· sending')).not.toBeInTheDocument();
  });

  test('a failed ack marks it with the reason instead of resolving it', () => {
    seed([]);
    act(() => {
      usePendingSay.getState().start('r-1', 'ship the retry migration');
      usePendingSay.getState().fail('r-1', 'not connected');
    });
    render(<Conversation />);
    expect(screen.getByText(/not sent — not connected/)).toBeInTheDocument();
  });
});

describe('Conversation — tour narration (tours decision 2)', () => {
  test('a tour lead is a Ginu line in the conversation, flagged as tour narration', () => {
    seed([{ kind: 'tour', text: 'Talk with Ginu here.' }]);
    render(<Conversation />);
    const row = screen.getByText('Talk with Ginu here.', { exact: false }).closest('[data-line-kind]')!;
    expect(row.getAttribute('data-line-kind')).toBe('tour');
    expect(row.textContent).toContain('tour');
    // Ginu's own words, not the faint machine catch-all
    expect(row.className).toContain('text-fg');
    expect(row.className).not.toContain('text-fg-faint');
  });
});


describe('Conversation — the tool line', () => {
  test('the latest tool label is one truncated line in sentence case', () => {
    useConversation.getState().apply(
      { lines: [], pending: [], speaking: {}, partial: '', turn_active: true,
        turn_tools: ['reading a.py', 'using claude docs and a very long label'], turn_count: 1 },
      1,
    );
    render(<Conversation />);
    const line = screen.getByTestId('turn-tool');
    expect(line).toHaveTextContent('Using claude docs and a very long label');
    expect(line.className).toContain('truncate');
  });
});

describe('Conversation — React keys', () => {
  test('two system rows that share their first 80 characters still get their own keys', () => {
    const head = '[background task update — a long enough shared opening to pass the key cut-off in this test, ';
    expect(head.length).toBeGreaterThan(80);
    const err = vi.spyOn(console, 'error').mockImplementation(() => {});
    seed([
      { kind: 'system', text: `${head}task alpha finished]` },
      { kind: 'system', text: `${head}task beta finished]` },
    ]);
    render(<Conversation />);
    const dup = err.mock.calls.filter((c) => String(c[0]).includes('same key'));
    err.mockRestore();
    expect(dup).toHaveLength(0);
    expect(screen.getByText(/task alpha finished/)).toBeInTheDocument();
    expect(screen.getByText(/task beta finished/)).toBeInTheDocument();
  });
});
