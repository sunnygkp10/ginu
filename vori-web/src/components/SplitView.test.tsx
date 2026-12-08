import { fireEvent, render, screen } from '@testing-library/react';
import { expect, test, vi } from 'vitest';
import { SplitView } from './SplitView';

test('closed shows only the list; open shows the reader and a close control that calls back', () => {
  const onClose = vi.fn();
  const { rerender } = render(<SplitView open={false} onClose={onClose} label="note" title="T" list={<p>the list</p>} reader={<p>the reader</p>} />);
  const root = document.querySelector('.vori-split') as HTMLElement;
  expect(root.dataset.open).toBe('false');
  expect(screen.queryByText('the reader')).toBeNull();
  rerender(<SplitView open onClose={onClose} label="note" title="T" list={<p>the list</p>} reader={<p>the reader</p>} />);
  expect(root.dataset.open).toBe('true');
  expect(root.querySelector('.vori-split-reader')).toHaveTextContent('the reader');
  expect(root.querySelector('.vori-split-list')).not.toHaveTextContent('the reader');
  fireEvent.click(screen.getByRole('button', { name: /Close note|Back to notes/ }));
  expect(onClose).toHaveBeenCalled();
  // closing keeps the last reader mounted while it slides away, but inert
  rerender(<SplitView open={false} onClose={onClose} label="note" title="T" list={<p>the list</p>} reader={null} />);
  expect(root.querySelector('.vori-split-reader')).toHaveAttribute('inert');
});
