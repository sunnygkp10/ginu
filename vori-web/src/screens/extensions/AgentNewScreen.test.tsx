/** permission modes §3.2 / T17: the builder's permissions ceiling. */
import { fireEvent, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, expect, test, vi } from 'vitest';
import { renderWithProviders as render } from '../../testUtils';
import { useWiredStore } from '../../store/wired';
import { AgentNewScreen } from './AgentNewScreen';

const send = vi.fn();
vi.mock('../../connection/connection', () => ({ connection: { act: (...a: unknown[]) => send(...a), query: vi.fn() } }));
vi.mock('../../editor/MonacoEditField', () => ({ default: () => null }));
beforeEach(() => { send.mockReset(); useWiredStore.setState({ ready: true, slices: new Set(), acts: null }); });

const ceilingGroup = () => screen.getByRole('radiogroup', { name: 'permissions ceiling' });
const ceilingRadio = (name: RegExp) =>
  Array.from(ceilingGroup().querySelectorAll('label')).find((l) => name.test(l.textContent ?? ''))!
    .querySelector('input')!;

function fillAndCreate() {
  fireEvent.change(screen.getByPlaceholderText('what Ginu will call it'), { target: { value: 'Art lead' } });
  fireEvent.change(screen.getByPlaceholderText(/when should this agent be picked/), { target: { value: 'art work' } });
  fireEvent.click(screen.getByRole('button', { name: 'accept' }));
  fireEvent.click(screen.getByRole('button', { name: 'create' }));
  return send.mock.calls.find((c) => c[0] === 'agent_create')![1] as Record<string, unknown>;
}

test('the ceiling defaults from the mandate and sends "" for the default', () => {
  render(<MemoryRouter><AgentNewScreen /></MemoryRouter>);
  expect(ceilingRadio(/^Full auto \(default\)/)).toBeChecked();
  expect(fillAndCreate().ceiling).toBe('');
});

test('a chosen ceiling is sent with the create', () => {
  render(<MemoryRouter><AgentNewScreen /></MemoryRouter>);
  fireEvent.click(ceilingRadio(/^Ask/));
  expect(fillAndCreate().ceiling).toBe('ask');
});

test('the default follows a mandate change until a ceiling is chosen', () => {
  render(<MemoryRouter><AgentNewScreen /></MemoryRouter>);
  fireEvent.click(screen.getByRole('radio', { name: /read-only/ }));
  expect(ceilingRadio(/^Read only \(default\)/)).toBeChecked();
  expect(fillAndCreate().ceiling).toBe('');
});
