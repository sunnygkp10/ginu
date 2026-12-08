import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';

const acts = vi.fn(() => 'rid');
vi.mock('../connection/connection', () => ({ connection: { act: (...a: unknown[]) => (acts as (...x: unknown[]) => string)(...a) } }));

import { useSession } from '../store/slices';
import { LATCH_MS, Player, nextChapterStart, previousChapterStart } from './Player';
import { PLAYER_ID, chapterFixtures, playerFixtures } from './playerFixtures';

const show = (slot: unknown) => act(() => { useSession.setState({ data: { player: slot } as never }); });
const mount = () => render(<Player chapters={chapterFixtures} stage={<i data-testid="st" />} />);
const click = (id: string) => fireEvent.click(screen.getByTestId(id));
const sent = () => acts.mock.calls.map((c) => (c as unknown[])[1]);

beforeEach(() => { acts.mockClear(); vi.useFakeTimers(); });
afterEach(() => vi.useRealTimers());

describe('glyph and hint per state', () => {
  test.each([
    ['idle', 'Play', false], ['playing', 'Pause', false], ['paused', 'Play', false],
    ['interrupted', 'Play', true], ['ended', 'Replay', false],
  ] as const)('%s shows %s', (state, label, hint) => {
    show(playerFixtures[state]);
    mount();
    expect(screen.getByTestId('toggle').getAttribute('aria-label')).toBe(label);
    expect(!!screen.queryByTestId('hint')).toBe(hint);
  });

  test('the stage slot renders, with or without a slice', () => {
    show({});
    mount();
    expect(screen.getByTestId('st')).toBeTruthy();
    expect(screen.queryByTestId('toggle')).toBeNull();
  });
});

describe('buttons', () => {
  test('play when paused, pause when playing — both name the recording', () => {
    show(playerFixtures.paused);
    const { unmount } = mount();
    click('toggle');
    expect(sent().at(-1)).toEqual({ cmd: 'play', id: PLAYER_ID });
    unmount();
    show(playerFixtures.playing);
    mount();
    click('toggle');
    expect(sent().at(-1)).toEqual({ cmd: 'pause', id: PLAYER_ID });
  });

  test('back and forward 5 s, clamped to the recording', () => {
    show(playerFixtures.paused);       // t = 45.25
    mount();
    click('back'); click('forward');
    expect(sent()).toEqual([
      { cmd: 'seek', t: 40.25, id: PLAYER_ID }, { cmd: 'seek', t: 50.25, id: PLAYER_ID },
    ]);
  });

  test('back near the start clamps to 0, forward near the end to the duration', () => {
    show({ ...playerFixtures.paused, t: 2 });
    const { unmount } = mount();
    click('back');
    expect(sent().at(-1)).toMatchObject({ t: 0 });
    unmount();
    show({ ...playerFixtures.paused, t: 118 });
    mount();
    click('forward');
    expect(sent().at(-1)).toMatchObject({ t: 120 });
  });

  test('next chapter seeks to the next start; disabled in the last chapter', () => {
    show(playerFixtures.paused);       // in "how" (30), next is 100
    const { unmount } = mount();
    click('next-chapter');
    expect(sent().at(-1)).toMatchObject({ cmd: 'seek', t: 100 });
    unmount();
    show(playerFixtures.ended);
    mount();
    expect((screen.getByTestId('next-chapter') as HTMLButtonElement).disabled).toBe(true);
  });
});

describe('the 3-second rule', () => {
  const ch = [{ id: 'a', title: 'A', start: 0 }, { id: 'b', title: 'B', start: 30 }, { id: 'c', title: 'C', start: 100 }];
  test('2 s into chapter 3 goes to chapter 2; 5 s in goes to chapter 3 start', () => {
    expect(previousChapterStart(ch, 102)).toBe(30);
    expect(previousChapterStart(ch, 105)).toBe(100);
  });
  test('the first chapter restarts at its start; before any chapter is 0', () => {
    expect(previousChapterStart(ch, 1)).toBe(0);
    expect(previousChapterStart(ch, 20)).toBe(0);
    expect(previousChapterStart([{ id: 'x', title: 'X', start: 10 }], 4)).toBe(0);
    expect(previousChapterStart([], 40)).toBe(0);
  });
  test('next chapter', () => {
    expect(nextChapterStart(ch, 0)).toBe(30);
    expect(nextChapterStart(ch, 100)).toBeNull();
  });
  test('the button seeks accordingly', () => {
    show({ ...playerFixtures.paused, t: 102 });
    mount();
    click('prev-chapter');
    expect(sent().at(-1)).toEqual({ cmd: 'seek', t: 30, id: PLAYER_ID });
  });
});

describe('optimistic latch', () => {
  test('a press shows its result at once and holds it until the slice agrees', () => {
    show(playerFixtures.paused);
    mount();
    click('toggle');
    expect(screen.getByTestId('toggle').getAttribute('aria-label')).toBe('Pause');
    show(playerFixtures.playing);                     // the Mac confirms
    expect(screen.getByTestId('toggle').getAttribute('aria-label')).toBe('Pause');
    act(() => { vi.advanceTimersByTime(LATCH_MS + 10); });
    expect(screen.getByTestId('toggle').getAttribute('aria-label')).toBe('Pause');
  });

  test('a press the Mac never confirms reverts after the latch', () => {
    show(playerFixtures.paused);
    mount();
    click('toggle');
    expect(screen.getByTestId('toggle').getAttribute('aria-label')).toBe('Pause');
    act(() => { vi.advanceTimersByTime(LATCH_MS + 10); });
    expect(screen.getByTestId('toggle').getAttribute('aria-label')).toBe('Play');
  });
});

describe('on a page (pageId)', () => {
  const onPage = (id: string) => render(<Player pageId={id} chapters={chapterFixtures} stage={<i data-testid="st" />} />);

  test("this page's recording gets play/pause and a seek bar; a seek sends the page id", () => {
    show(playerFixtures.paused);
    onPage(PLAYER_ID);
    expect(screen.getByTestId('toggle')).toBeTruthy();
    const track = screen.getByTestId('seek-track');
    expect(track.getAttribute('aria-valuenow')).toBe('45');
    fireEvent.keyDown(track, { key: 'ArrowRight' });
    expect(sent()).toContainEqual({ cmd: 'seek', t: 50.25, id: PLAYER_ID });
  });

  test("another page's recording gives this page no controls, only its frame", () => {
    show(playerFixtures.playing);
    onPage('pg-someoneelse');
    expect(screen.getByTestId('st')).toBeTruthy();
    expect(screen.queryByTestId('toggle')).toBeNull();
    expect(screen.queryByTestId('seek-track')).toBeNull();
  });
});
