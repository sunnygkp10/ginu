/**
 * htmlpad 2.6: the karaoke reads the playout clock, the number the page's
 * cues fire on. At the desk that is the Mac's own `level.spoken`; on the
 * phone it is the same minus the playout lag, so a word lights as it is
 * heard rather than as it is sent.
 */
import { act } from '@testing-library/react';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import { renderWithProviders as render } from '../../testUtils';
import { playoutClock } from '../../pages/playoutClock';
import { useLive } from '../../store/live';
import { useConversation } from '../../store/slices';
import { Conversation } from './Conversation';

vi.mock('../../scratchpad/MarkdownView', () => ({
  default: ({ text }: { text: string }) => <div data-testid="markdown-stub">{text}</div>,
}));

const TEXT = 'One two three.';
// (seconds, characters said by then), each timed to its word's start
const CUES = [[0.0, 3], [0.3, 7], [0.6, 14]];

function seed() {
  useConversation.getState().apply(
    { lines: [], pending: [], speaking: { text: TEXT, cues: CUES, n: 5, spoken_chars: 0 },
      partial: '', turn_active: true, turn_tools: [], turn_count: 1 },
    1,
  );
}

/** The text drawn faint, i.e. not yet heard. */
function faint(container: HTMLElement): string {
  return Array.from(container.querySelectorAll('span.text-fg-faint'))
    .map((e) => e.textContent ?? '').join('').trim();
}

beforeEach(() => {
  playoutClock.setLag(0);
  playoutClock.setSentence(null);    // each test is a fresh sentence
  seed();
});
afterEach(() => {
  playoutClock.setLag(0);
  useLive.setState({ level: null });
});

test('at the desk the line lights up to the word the Mac is playing', () => {
  const { container } = render(<Conversation />);
  act(() => { useLive.setState({ level: { activity: 'speaking', in: 0, out: 0.3, spoken: 0.35 } }); });
  expect(faint(container)).toBe('three.');
});

test('on the phone the same frame lights only what has been heard', () => {
  playoutClock.setLag(0.2);
  const { container } = render(<Conversation />);
  act(() => { useLive.setState({ level: { activity: 'speaking', in: 0, out: 0.3, spoken: 0.35 } }); });
  // 0.35 s sent, 0.15 s heard: "two" has not been heard yet
  expect(faint(container)).toBe('two three.');
});
