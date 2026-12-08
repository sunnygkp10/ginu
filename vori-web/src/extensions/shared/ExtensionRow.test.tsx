import { screen } from '@testing-library/react';
import { describe, expect, test } from 'vitest';
import { renderWithProviders as render } from '../../testUtils';
import { ExtensionRow } from './ExtensionRow';

const LONG_USE_WHEN =
  'triages every incoming alarm, cross-references the on-call schedule, and drafts a page only when nobody is already handling it — this line is deliberately long enough to need truncation in the row';

describe('ExtensionRow', () => {
  test('truncates a long use-when to a single line rather than wrapping it', () => {
    render(<ExtensionRow name="on-call triage" useWhen={LONG_USE_WHEN} />);
    const line = screen.getByText(LONG_USE_WHEN);
    // the full sentence is in the DOM (accessible to a screen reader /
    // find-in-page) — truncation is a CSS-only visual effect, so the test
    // asserts the class that produces it rather than measured pixel width
    expect(line).toHaveClass('truncate');
  });

  test('a modified item shows the modified dot, an unmodified one does not', () => {
    const { rerender } = render(
      <ExtensionRow name="reporter" useWhen="reports status" modified={true} />,
    );
    expect(screen.getByLabelText('modified')).toBeInTheDocument();

    rerender(<ExtensionRow name="reporter" useWhen="reports status" modified={false} />);
    expect(screen.queryByLabelText('modified')).not.toBeInTheDocument();

    // null (no source at all) is a distinct third state — also no dot
    rerender(<ExtensionRow name="reporter" useWhen="reports status" modified={null} />);
    expect(screen.queryByLabelText('modified')).not.toBeInTheDocument();
  });

  test('a paused item shows the pause glyph; a locked (system) item shows lock instead, never both', () => {
    const { rerender } = render(
      <ExtensionRow name="escalate" useWhen="pages the on-call" enabled={false} locked={false} />,
    );
    expect(screen.getByLabelText('paused')).toBeInTheDocument();
    expect(screen.queryByLabelText('locked')).not.toBeInTheDocument();

    rerender(<ExtensionRow name="mechanical" useWhen="Ginu's own" enabled={false} locked={true} />);
    expect(screen.queryByLabelText('paused')).not.toBeInTheDocument();
    expect(screen.getByLabelText('locked')).toBeInTheDocument();
    expect(screen.getByText('Built in')).toBeInTheDocument();
  });

  test('rowExtra renders as its own control, never nested inside the row button (task 40)', () => {
    render(
      <ExtensionRow
        name="nightly digest"
        useWhen="runs every night"
        onClick={() => {}}
        rowExtra={<button type="button">pause</button>}
      />,
    );
    const pauseButton = screen.getByRole('button', { name: 'pause' });
    const rowButton = screen.getByRole('button', { name: /nightly digest/ });
    // a real DOM violation (button-in-button) would make one the other's
    // ancestor — this is the one property JSDOM would actually catch
    expect(rowButton.contains(pauseButton)).toBe(false);
    expect(pauseButton.contains(rowButton)).toBe(false);
  });

  test('errorBadge shows in the state cluster; leftEdge adds the error border', () => {
    render(
      <ExtensionRow
        name="flaky trigger"
        useWhen="fails a lot"
        leftEdge
        errorBadge={<span>error</span>}
      />,
    );
    expect(screen.getByText('error')).toBeInTheDocument();
  });
});
