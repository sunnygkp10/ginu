/**
 * The throwaway fixture render the extshell brief asks for: no backend is
 * wired yet, so this proves the kit composes — list, row and empty state
 * together — over hardcoded sample rows covering a normal item, a
 * modified item, a paused item, and the zero-item case.
 */
import { screen } from '@testing-library/react';
import { describe, expect, test } from 'vitest';
import { renderWithProviders as render } from '../../testUtils';
import { EmptyState } from '../../components/EmptyState';
import { ExtensionList } from './ExtensionList';
import { ExtensionRow } from './ExtensionRow';
import type { ExtensionSummary } from './types';

const FIXTURE_ITEMS: ExtensionSummary[] = [
  {
    kind: 'agent', slug: 'reporter', name: 'reporter', use_when: 'summarizes standup notes',
    enabled: true, system: false, products: ['ginu'], modified: false, update_available: false,
  },
  {
    kind: 'agent', slug: 'escalate', name: 'escalate', use_when: 'pages the on-call rotation',
    enabled: true, system: false, products: [], modified: true, update_available: true,
  },
  {
    kind: 'agent', slug: 'archivist', name: 'archivist', use_when: 'files closed threads',
    enabled: false, system: false, products: [], modified: null, update_available: false,
  },
];

function FixtureList({ items }: { items: ExtensionSummary[] }) {
  return (
    <ExtensionList
      title="agents"
      isEmpty={items.length === 0}
      emptyState={
        <EmptyState
          icon={<span data-testid="icon" />}
          message="no agents yet"
          sayItHint="“make an agent that triages alarms”"
        />
      }
    >
      {items.map((item) => (
        <ExtensionRow
          key={item.slug}
          name={item.name}
          useWhen={item.use_when}
          products={item.products}
          modified={item.modified}
          updateAvailable={item.update_available}
          enabled={item.enabled}
          locked={item.system}
        />
      ))}
    </ExtensionList>
  );
}

describe('the shared kit composed over fixture data', () => {
  test('a normal, a modified, and a paused item all render distinctly', () => {
    render(<FixtureList items={FIXTURE_ITEMS} />);
    expect(screen.getByText('reporter')).toBeInTheDocument();
    expect(screen.getByText('escalate')).toBeInTheDocument();
    expect(screen.getByText('archivist')).toBeInTheDocument();

    // only escalate is modified
    expect(screen.getAllByLabelText('modified')).toHaveLength(1);
    // only archivist (enabled: false, not locked) is paused
    expect(screen.getAllByLabelText('paused')).toHaveLength(1);
    // no fixture row is a locked system item
    expect(screen.queryByLabelText('locked')).not.toBeInTheDocument();
  });

  test('zero items renders the empty state instead of any row', () => {
    render(<FixtureList items={[]} />);
    expect(screen.getByText('no agents yet')).toBeInTheDocument();
    expect(screen.queryByText('reporter')).not.toBeInTheDocument();
  });
});
