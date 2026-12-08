// The pane's own copy button (Scratchpad.tsx's CopyRawButton) copies the
// whole pushed source — a user who wants one PowerShell line out of a
// longer markdown push had no way to grab just that line. Every fenced
// code block now carries its own small copy button (renderers.tsx's
// `CodeBlockCopyButton`), so this checks the fence actually has one and
// that clicking it copies exactly that fence's text: no ``` fences, no
// language tag, nothing from the rest of the document.
import { act, fireEvent, screen } from '@testing-library/react';
import { beforeEach, describe, expect, test, vi } from 'vitest';
import { renderWithProviders as render } from '../testUtils';
import MarkdownView from './MarkdownView';

const PYTHON = '```python\ndef f():\n    return 1  # one\n```';
const TWO_FENCES = '```bash\necho one\n```\n\nsome text between\n\n```bash\necho two\n```';

describe('MarkdownView fenced code blocks: copy button', () => {
  beforeEach(() => {
    Object.defineProperty(navigator, 'clipboard', {
      value: { writeText: vi.fn().mockResolvedValue(undefined) },
      configurable: true,
    });
  });

  test('a fails-if-missing check: a fenced block carries its own copy button', () => {
    render(<MarkdownView text={PYTHON} />);
    expect(screen.getByRole('button', { name: 'copy code' })).toBeInTheDocument();
  });

  test('clicking it copies exactly that block\'s text — no fence, no language tag', async () => {
    render(<MarkdownView text={PYTHON} />);
    fireEvent.click(screen.getByRole('button', { name: 'copy code' }));
    await act(async () => {});
    expect(navigator.clipboard.writeText).toHaveBeenCalledWith('def f():\n    return 1  # one');
  });

  test('each fence copies its own text, not the other one\'s or the whole pane', async () => {
    render(<MarkdownView text={TWO_FENCES} />);
    const buttons = screen.getAllByRole('button', { name: 'copy code' });
    expect(buttons).toHaveLength(2);
    fireEvent.click(buttons[1]);
    await act(async () => {});
    expect(navigator.clipboard.writeText).toHaveBeenCalledWith('echo two');
    expect(navigator.clipboard.writeText).not.toHaveBeenCalledWith(expect.stringContaining('some text between'));
  });
});
