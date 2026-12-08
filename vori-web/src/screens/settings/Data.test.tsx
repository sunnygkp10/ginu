/** Settings › Data: the setting comes first and the long disclosure is opened
 *  on request, so Agreement and Import context are not pushed below the fold. */
import { fireEvent, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { expect, test, vi } from 'vitest';
import { renderWithProviders as render } from '../../testUtils';
import { DataGroup } from './Data';

vi.mock('../../connection/connection', () => ({ connection: { act: vi.fn(), query: vi.fn() } }));

test('the usage disclosure is collapsed until asked for', () => {
  render(<MemoryRouter><DataGroup /></MemoryRouter>);
  const toggle = screen.getByRole('button', { name: 'What is sent and why' });
  expect(toggle).toHaveAttribute('aria-expanded', 'false');
  expect(document.getElementById('usage-disclosure')).toBeNull();
  expect(screen.getByText('Send basic usage reports')).toBeInTheDocument();
  fireEvent.click(toggle);
  expect(toggle).toHaveAttribute('aria-expanded', 'true');
  expect(document.getElementById('usage-disclosure')).not.toBeNull();
  expect(document.getElementById('usage-disclosure')!.textContent).toContain('Purpose and basis');
});
