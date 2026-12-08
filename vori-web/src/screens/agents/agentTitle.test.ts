import { expect, test } from 'vitest';
import { agentTitle } from './AgentPanel';

test('an agent is named by its task title, and by its label only when it has none', () => {
  expect(agentTitle({ label: 'u', title: 'UX audit of every desktop page' })).toBe('UX audit of every desktop page');
  expect(agentTitle({ label: 'u', title: '  ' })).toBe('u');
  expect(agentTitle({ label: 'u' })).toBe('u');
});
