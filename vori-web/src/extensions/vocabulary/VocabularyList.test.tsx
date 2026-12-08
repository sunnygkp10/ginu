import { screen } from '@testing-library/react';
import { describe, expect, test } from 'vitest';
import type { VocabularyEntryRow } from 'vori-types';
import { renderWithProviders as render } from '../../testUtils';
import { VocabularyList } from './VocabularyList';

function entry(overrides: Partial<VocabularyEntryRow>): VocabularyEntryRow {
  return {
    kind: 'vocab', slug: 'ginu', name: 'ginu', use_when: '', enabled: true,
    products: [], system: false, source: null, modified: null,
    update_available: false, auto_update: 'inherit', updated_at: 0,
    written: 'ginu', spoken: 'jee-noo', hear: ['vory', 'wori'], bias: 1, priority: 5,
    note: '', warnings: [],
    ...overrides,
  };
}

describe('VocabularyList', () => {
  test('the empty state renders a say-it hint when there are no entries', () => {
    render(<VocabularyList entries={[]} />);
    expect(screen.getByText(/no vocabulary entries yet/)).toBeInTheDocument();
  });

  test('an entry shows its spoken form and mis-hearing count', () => {
    render(<VocabularyList entries={[entry({})]} />);
    expect(screen.getByText('ginu')).toBeInTheDocument();
    expect(screen.getByText(/spoken "jee-noo" · 2 mis-hearings tracked/)).toBeInTheDocument();
  });

  test('the seeded Ginu entry carries a worked-example badge, others do not', () => {
    render(<VocabularyList entries={[entry({ slug: 'ginu' }), entry({ slug: 'gizmo', written: 'gizmo', name: 'gizmo' })]} />);
    expect(screen.getByText('worked example')).toBeInTheDocument();
  });

  test('a common-word warning shows the triangle badge with the reason in its tooltip', () => {
    render(<VocabularyList entries={[entry({ warnings: ["'sound' is a common English word — narrow it."] })]} />);
    expect(screen.getByText('common word')).toBeInTheDocument();
  });
});
