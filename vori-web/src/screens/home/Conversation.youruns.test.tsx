/**
 * Consecutive `you` entries are one block under one label. Display only:
 * anything else between them (a Ginu reply, a status line, a divider) starts
 * a fresh labelled block. The wire prints a `rule` line before the user's turns, so
 * the run must survive those too.
 */
import { screen } from '@testing-library/react';
import { beforeEach, describe, expect, test } from 'vitest';
import { renderWithProviders as render } from '../../testUtils';
import { useConversation } from '../../store/slices';
import { Conversation } from './Conversation';

function seed(lines: { kind: string; text: string }[]) {
  useConversation.getState().apply(
    { lines, pending: [], speaking: {}, partial: '', turn_active: false, turn_tools: [], turn_count: 0 },
    1,
  );
}
const labels = () => screen.queryAllByText('▌ robin');
const you = (t: string) => ({ kind: 'you', text: `▌ robin  ${t}` });
const rule = { kind: 'rule', text: '──────────' };

beforeEach(() => seed([]));

describe('Conversation — runs of the user\'s turns', () => {
  test('user, user, user → one label, sentences in one block', () => {
    seed([you('one.'), rule, you('two.'), rule, you('three.')]);
    render(<Conversation />);
    expect(labels()).toHaveLength(1);
    expect(screen.getByText('one. two. three.')).toBeInTheDocument();
  });

  test('user, Ginu, user → two labels', () => {
    seed([you('one.'), { kind: 'header', text: '▌ Ginu' }, { kind: 'claude', text: '  Sure.' }, rule, you('two.')]);
    render(<Conversation />);
    expect(labels()).toHaveLength(2);
  });

  test('user, system line, user → two labels', () => {
    seed([you('one.'), { kind: 'mark', text: '   ✂ interrupted' }, you('two.')]);
    render(<Conversation />);
    expect(labels()).toHaveLength(2);
    expect(screen.getByText('✂ interrupted')).toBeInTheDocument();
  });

  test('user, divider, user → two labels', () => {
    seed([you('one.'), { kind: 'resumed', text: 'resumed' }, you('two.')]);
    render(<Conversation />);
    expect(labels()).toHaveLength(2);
  });

  test('the label is the profile name the wire carries, not a fixed one', () => {
    seed([{ kind: 'you', text: '▌ ansh  hello.' }, { kind: 'you', text: '▌ ansh  again.' }]);
    render(<Conversation />);
    expect(screen.getAllByText('▌ ansh')).toHaveLength(1);
    expect(screen.queryByText('▌ robin')).not.toBeInTheDocument();
  });

  test('an unnamed profile reads as "you", bare lines included', () => {
    seed([{ kind: 'you', text: '▌ you  hello.' }, { kind: 'you', text: 'again.' }]);
    render(<Conversation />);
    expect(screen.getAllByText('▌ you')).toHaveLength(1);
    expect(screen.getByText('hello. again.')).toBeInTheDocument();
  });
});
