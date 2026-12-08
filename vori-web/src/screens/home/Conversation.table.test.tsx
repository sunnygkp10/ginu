// Real MarkdownView, deliberately unmocked (Conversation.test.tsx stubs it):
// this file exists to prove a GFM pipe table in a reply becomes a <table>.
import { screen, within } from '@testing-library/react';
import { renderWithProviders as render } from '../../testUtils';
import { beforeEach, describe, expect, test } from 'vitest';
import { useConversation } from '../../store/slices';
import { Conversation } from './Conversation';
import { joinMarkdownLines } from './Conversation';

function seed(lines: { kind: string; text: string; markdown?: boolean }[]) {
  useConversation.getState().apply(
    { lines, pending: [], speaking: {}, partial: '', turn_active: false, turn_tools: [], turn_count: 0 },
    1,
  );
}

const TABLE = '  | name | qty |\n|---|---|\n| apples | 3 |\n| pears | 5 |';

beforeEach(() => seed([]));

describe('Conversation — GFM tables', () => {
  test('a markdown reply with a pipe table renders a real <table> with the right cells', async () => {
    seed([
      { kind: 'claude', text: '  Here you go:', markdown: true },
      { kind: 'claude', text: TABLE, markdown: true },
      { kind: 'claude', text: '  All done.', markdown: true },
    ]);
    render(<Conversation />);

    const table = await screen.findByRole('table');
    expect(within(table).getAllByRole('columnheader').map((c) => c.textContent)).toEqual(['name', 'qty']);
    expect(within(table).getAllByRole('cell').map((c) => c.textContent)).toEqual(['apples', '3', 'pears', '5']);
    // the sentence after the table is a paragraph, not a swallowed row
    expect(await screen.findByText('All done.')).toBeInTheDocument();
    expect(within(table).queryByText('All done.')).not.toBeInTheDocument();
  });

  test('a table in a line NOT flagged markdown still renders as a table', async () => {
    seed([{ kind: 'claude', text: TABLE }]);
    render(<Conversation />);
    expect(await screen.findByRole('table')).toBeInTheDocument();
  });

  test('joinMarkdownLines fences multi-row blocks with blank lines, keeps list lines tight', () => {
    expect(joinMarkdownLines(['- a', '- b'])).toBe('- a\n- b');
    expect(joinMarkdownLines(['x', '| a |\n|---|', 'y'])).toBe('x\n\n| a |\n|---|\n\ny');
  });
});
