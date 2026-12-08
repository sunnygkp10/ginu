import { fireEvent, screen } from '@testing-library/react';
import { beforeEach, expect, test, vi } from 'vitest';
import { renderWithProviders as render } from '../testUtils';
import { ResyncButton } from './ResyncButton';

const resync = vi.hoisted(() => vi.fn());
const remote = vi.hoisted(() => ({ is: false }));
vi.mock('../connection/connection', () => ({ connection: { resync } }));
vi.mock('../remote/connect', () => ({ isRemoteClient: () => remote.is }));
beforeEach(() => { resync.mockReset(); });

test('a local desktop shows nothing: it is always current', () => {
  remote.is = false;
  const { container } = render(<ResyncButton />);
  expect(container).toBeEmptyDOMElement();
});

test('a remote client gets one icon button that force-refreshes, no menu', () => {
  remote.is = true;
  render(<ResyncButton />);
  fireEvent.click(screen.getByRole('button', { name: 'resync' }));
  expect(resync).toHaveBeenCalledTimes(1);
  expect(screen.queryByRole('menu')).toBeNull();
});
