/** permission modes §3.2 / T17: an agent's permissions ceiling. */
import { act, fireEvent, screen } from '@testing-library/react';
import { beforeEach, expect, test, vi } from 'vitest';
import { renderWithProviders as render } from '../../testUtils';
import { useWiredStore } from '../../store/wired';
import { AgentCeiling } from './AgentCeiling';

const send = vi.fn();
vi.mock('../../connection/connection', () => ({ connection: { act: (...a: unknown[]) => send(...a), query: vi.fn() } }));
beforeEach(() => { send.mockReset(); useWiredStore.setState({ ready: true, slices: new Set(), acts: null }); });
const radio = (name: string) => screen.getByRole('radio', { name: new RegExp(`^${name}`) });

test('four rows; a code agent defaults to Full auto, a read-only one to Read only', () => {
  const { unmount } = render(<AgentCeiling slug="artlead" mandate="code" />);
  expect(screen.getAllByRole('radio')).toHaveLength(4);
  expect(radio('Full auto')).toHaveAttribute('aria-checked', 'true');
  expect(radio('Full auto')).toHaveTextContent('(default)');
  unmount();
  render(<AgentCeiling slug="scout" mandate="read_only" />);
  expect(radio('Read only')).toHaveAttribute('aria-checked', 'true');
});
test('a stored ceiling is the checked row; choosing another sends the act', () => {
  render(<AgentCeiling slug="artlead" mandate="code" ceiling="edit" />);
  expect(radio('Edit automatically')).toHaveAttribute('aria-checked', 'true');
  fireEvent.click(radio('Ask'));
  expect(send).toHaveBeenCalledWith('set_agent_ceiling', { slug: 'artlead', ceiling: 'ask' }, expect.any(Function));
  expect(radio('Ask')).toHaveAttribute('aria-busy', 'true');
});
test('choosing the default puts it back on the mandate default ("")', () => {
  render(<AgentCeiling slug="artlead" mandate="code" ceiling="edit" />);
  fireEvent.click(radio('Full auto'));
  expect(send).toHaveBeenCalledWith('set_agent_ceiling', { slug: 'artlead', ceiling: '' }, expect.any(Function));
});
test('a refusal is said, not swallowed', () => {
  render(<AgentCeiling slug="artlead" mandate="code" />);
  fireEvent.click(radio('Read only'));
  act(() => send.mock.calls[0][2](false, 'the vault is not open this session'));
  expect(screen.getByRole('alert')).toHaveTextContent('the vault is not open');
});
test('Ginu’s own agents show their fixed ceiling, with no control', () => {
  render(<AgentCeiling slug="analyst" mandate="read_only" system />);
  expect(screen.queryByRole('radio')).toBeNull();
  expect(screen.getByText(/fixed for Ginu’s own agents/)).toHaveTextContent('Read only');
});
test('an older server: the rows say they cannot be changed and send nothing', () => {
  useWiredStore.setState({ acts: new Set(['approve']) });
  render(<AgentCeiling slug="artlead" mandate="code" />);
  fireEvent.click(radio('Ask'));
  expect(send).not.toHaveBeenCalled();
  expect(screen.getByText('This server cannot set a ceiling from here.')).toBeVisible();
});
