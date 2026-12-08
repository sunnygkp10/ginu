import { render, screen } from '@testing-library/react';
import { describe, expect, test } from 'vitest';
import { SourceView } from './SourceView';

describe('SourceView', () => {
  test('renders the template text, verbatim', () => {
    render(<SourceView template="<h1>{{ headline }}</h1>" styles="" />);
    expect(screen.getByText('headline', { exact: false })).toBeInTheDocument();
  });

  test('has no textarea, contenteditable or input anywhere — decision 12', () => {
    const { container } = render(
      <SourceView template="<h1>{{ headline }}</h1>" styles="h1 { color: var(--fg); }" />,
    );
    expect(container.querySelector('textarea')).toBeNull();
    expect(container.querySelector('input')).toBeNull();
    expect(container.querySelector('[contenteditable]')).toBeNull();
    expect(container.querySelector('[contenteditable="true"]')).toBeNull();
  });

  test('a hostile template renders as inert text, never live markup', () => {
    const { container } = render(
      <SourceView template='<script>window.__pwned = true</script>' styles="" />,
    );
    // no real <script> element was created anywhere in this component's tree
    expect(container.querySelector('script')).toBeNull();
    expect(screen.getByText('window.__pwned = true', { exact: false })).toBeInTheDocument();
  });

  test('an empty template says so rather than rendering a blank block', () => {
    render(<SourceView template="" styles="" />);
    expect(screen.getByText('(empty)')).toBeInTheDocument();
  });

  test('styles are shown only when there are any', () => {
    const { rerender, queryByText } = render(<SourceView template="<p>x</p>" styles="" />);
    expect(queryByText('styles')).toBeNull();
    rerender(<SourceView template="<p>x</p>" styles="p { color: var(--fg); }" />);
    expect(queryByText('styles')).not.toBeNull();
  });
});
