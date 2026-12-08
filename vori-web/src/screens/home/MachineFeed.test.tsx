/**
 * D1 (machine-channel-tasks.md, §L155): seeds a slice directly — this
 * component reads only its own props, no store — with a pause gap and a
 * multi-line tool row, and asserts the since-pause divider lands at the
 * right position and the phone-width truncate/expand behaviour works.
 * `useIsDesktop`/`matchMedia` are deliberately never touched: the phone
 * vs desktop split is plain CSS (`md:` overrides), so nothing here needs
 * to fake a viewport — see MachineFeed.tsx's own doc comment.
 */
import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, test } from 'vitest';
import { MachineFeed, type MachineLine } from './MachineFeed';

function seed(lines: MachineLine[], pauseAt = 0) {
  return { lines, pause_at: pauseAt };
}

/** exact class-token membership — `toContain('whitespace-pre')` would also
 *  match the unrelated `md:whitespace-pre-wrap` override that's always
 *  present, so every check here needs the real token list, not a substring. */
function classes(el: HTMLElement): string[] {
  return el.className.split(/\s+/).filter(Boolean);
}

describe('MachineFeed — glyphs', () => {
  test('every machine kind renders with its existing (wire-baked) glyph', () => {
    const lines: MachineLine[] = [
      { kind: 'notice', text: '   ✔ [convkinds] finished' },
      { kind: 'tool', text: '   ⟩ Read · vori/ui.py' },
      { kind: 'gate', text: '   (discarded: "hey")' },
      { kind: 'device', text: '   remote: phone connected' },
      { kind: 'command', text: '   /help' },
      { kind: 'held', text: '   merged task/foo while you were away' },
      { kind: 'error', text: '   ✗ [worker] failed' },
      { kind: 'diff.add', text: '+ new line' },
      { kind: 'diff.remove', text: '- old line' },
    ];
    render(<MachineFeed machine={seed(lines)} turnCount={0} />);

    expect(screen.getByText('✔ [convkinds] finished')).toBeInTheDocument();
    expect(screen.getByText('⟩ Read · vori/ui.py')).toBeInTheDocument();
    expect(screen.getByText('(discarded: "hey")')).toBeInTheDocument();
    expect(screen.getByText('remote: phone connected')).toBeInTheDocument();
    expect(screen.getByText('/help')).toBeInTheDocument();
    expect(screen.getByText('merged task/foo while you were away')).toBeInTheDocument();
    expect(screen.getByText('✗ [worker] failed')).toBeInTheDocument();
    expect(screen.getByText('+ new line')).toBeInTheDocument();
    expect(screen.getByText('- old line')).toBeInTheDocument();
  });

  test('error (and diff.remove, the same backend severity) carry --error; nothing else does', () => {
    const lines: MachineLine[] = [
      { kind: 'error', text: '✗ failed' },
      { kind: 'diff.remove', text: '- gone' },
      { kind: 'notice', text: '✔ fine' },
    ];
    render(<MachineFeed machine={seed(lines)} turnCount={0} />);

    expect(classes(screen.getByText('✗ failed'))).toContain('text-error');
    expect(classes(screen.getByText('- gone'))).toContain('text-error');
    expect(classes(screen.getByText('✔ fine'))).not.toContain('text-error');
  });
});

describe('MachineFeed — since-pause divider', () => {
  test('draws between the rows that existed before the pause and the ones after', () => {
    const before: MachineLine[] = [
      { kind: 'notice', text: 'before 1' },
      { kind: 'notice', text: 'before 2' },
    ];
    const { rerender } = render(<MachineFeed machine={seed(before, 0)} turnCount={0} />);
    expect(screen.queryByRole('separator')).not.toBeInTheDocument();

    // pause begins now (pause_at flips 0 -> non-zero), no new rows yet
    const pauseAt = 1_757_000_000; // arbitrary real-looking unix seconds
    rerender(<MachineFeed machine={seed(before, pauseAt)} turnCount={0} />);

    const after = [...before, { kind: 'held', text: 'held during pause' } as MachineLine];
    rerender(<MachineFeed machine={seed(after, pauseAt)} turnCount={0} />);

    const rows = screen.getAllByRole('button').map((el) => el.textContent);
    const divider = screen.getByRole('separator');
    expect(rows).toEqual(['before 1', 'before 2', 'held during pause']);
    // the divider sits after the two pre-pause rows and before the held row
    expect(divider.compareDocumentPosition(screen.getByText('before 2')) & Node.DOCUMENT_POSITION_PRECEDING)
      .toBeTruthy();
    expect(divider.compareDocumentPosition(screen.getByText('held during pause')) & Node.DOCUMENT_POSITION_FOLLOWING)
      .toBeTruthy();

    // resume: pause_at back to 0 — the divider is gone even though the
    // rows it separated are all still there
    rerender(<MachineFeed machine={seed(after, 0)} turnCount={0} />);
    expect(screen.queryByRole('separator')).not.toBeInTheDocument();
  });
});

describe('MachineFeed — turn-tick hairline', () => {
  test('draws when the conversation turn counter advances', () => {
    const lines: MachineLine[] = [{ kind: 'tool', text: 'first' }];
    const { rerender } = render(<MachineFeed machine={seed(lines)} turnCount={3} />);
    expect(screen.queryByText('turn 4')).not.toBeInTheDocument();

    const more = [...lines, { kind: 'tool', text: 'second' } as MachineLine];
    rerender(<MachineFeed machine={seed(more)} turnCount={4} />);

    expect(screen.getByText('turn 4')).toBeInTheDocument();
  });
});

describe('MachineFeed — phone-width truncate/expand', () => {
  test('a multi-line tool row collapses to one line and expands to whitespace-pre on tap', () => {
    const command = 'ran a script:\n  step one\n  step two';
    render(<MachineFeed machine={seed([{ kind: 'tool', text: command }])} turnCount={0} />);

    // getByText's default normalizer collapses embedded newlines to spaces
    // (the exact thing `whitespace-nowrap` does visually pre-expand), so
    // matching the raw multi-line string needs the element's real textContent
    const row = screen.getByRole('button');
    expect(row.textContent).toBe(command);
    expect(classes(row)).toContain('whitespace-nowrap');
    expect(classes(row)).not.toContain('whitespace-pre');
    expect(row.getAttribute('aria-expanded')).toBe('false');

    fireEvent.click(row);

    expect(row.getAttribute('aria-expanded')).toBe('true');
    expect(classes(row)).toContain('whitespace-pre');
    expect(classes(row)).not.toContain('whitespace-nowrap');
  });

  test('a single-line row expands to normal wrap, not whitespace-pre', () => {
    render(<MachineFeed machine={seed([{ kind: 'notice', text: 'a perfectly ordinary line' }])} turnCount={0} />);

    const row = screen.getByText('a perfectly ordinary line');
    fireEvent.click(row);

    expect(classes(row)).toContain('whitespace-normal');
    expect(classes(row)).not.toContain('whitespace-pre');
  });

  test('desktop always shows the full text regardless of expanded state', () => {
    const command = 'a\nb\nc';
    render(<MachineFeed machine={seed([{ kind: 'tool', text: command }])} turnCount={0} />);
    const row = screen.getByRole('button');
    expect(row.textContent).toBe(command);
    // the md: overrides are present unconditionally, collapsed or not
    expect(classes(row)).toContain('md:whitespace-pre-wrap');
  });
});
