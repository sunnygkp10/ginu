import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { TextArea, TextField } from './Field';

describe('field components', () => {
  it('associates the label with the control', () => {
    render(<TextField label="Name" />);
    expect(screen.getByLabelText('Name').tagName).toBe('INPUT');
  });

  it('an error sets aria-invalid and describes the control, with text not colour alone', () => {
    render(<TextField label="Name" error="Required" hint="Shown in the list" />);
    const input = screen.getByLabelText('Name');
    expect(input).toHaveAttribute('aria-invalid', 'true');
    const described = input.getAttribute('aria-describedby') ?? '';
    expect(described).toContain(screen.getByText('Required').id);
    expect(described).toContain(screen.getByText('Shown in the list').id);
    expect(screen.getByRole('alert').querySelector('svg')).not.toBeNull();
  });

  it('is not invalid without an error', () => {
    render(<TextField label="Name" />);
    expect(screen.getByLabelText('Name')).not.toHaveAttribute('aria-invalid');
  });

  it('maps size to the control-height tokens, compact by default', () => {
    render(<>
      <TextField aria-label="a" />
      <TextField aria-label="b" size="touch" />
      <TextArea aria-label="c" size="default" />
    </>);
    expect(screen.getByLabelText('a').className).toContain('min-h-[var(--control-h-compact)]');
    expect(screen.getByLabelText('b').className).toContain('min-h-[var(--control-h-touch)]');
    expect(screen.getByLabelText('c').className).toContain('min-h-[var(--control-h)]');
  });

  it('renders the bare control and lays it out with className when there is no chrome', () => {
    const { container } = render(<TextField aria-label="a" className="w-32" mono />);
    const el = screen.getByLabelText('a');
    expect(container.firstChild).toBe(el);
    expect(el.className).toContain('w-32');
    expect(el.className).toContain('font-mono');
  });

  it('fills the row unless the caller sizes it', () => {
    render(<><TextField aria-label="a" /><TextField aria-label="b" className="w-32 flex-none" /></>);
    expect(screen.getByLabelText('a').className).toContain('w-full');
    expect(screen.getByLabelText('b').className).not.toContain('w-full');
  });

  it('forwards a ref to the control', () => {
    let el: HTMLInputElement | null = null;
    render(<TextField aria-label="a" ref={(n) => { el = n; }} />);
    expect(el).toBe(screen.getByLabelText('a'));
  });

  it('never suppresses the global focus ring', () => {
    render(<TextField aria-label="a" />);
    expect(screen.getByLabelText('a').className).not.toContain('outline-none');
  });

  it('outlines a control with --control-edge, not the divider colour', () => {
    render(<><TextField aria-label="a" /><TextArea aria-label="b" /></>);
    for (const l of ['a', 'b']) {
      const c = screen.getByLabelText(l).className;
      expect(c).toContain('border-control-edge');
      expect(c).not.toContain('border-line');
    }
  });

  it('must fill from the surface level and never from the base or a literal', () => {
    render(<><TextField aria-label="a" /><TextArea aria-label="b" /></>);
    for (const l of ['a', 'b']) {
      const c = screen.getByLabelText(l).className;
      expect(c).toContain('bg-field');
      expect(c.split(/\s+/)).not.toEqual(expect.arrayContaining(['bg-bg']));
      expect(c.split(/\s+/)).not.toEqual(expect.arrayContaining(['bg-sunken']));
    }
  });

  it('a bare field has no fill, outline or padding and leaves focus to its container', () => {
    render(<TextField bare aria-label="a" className="flex-1 text-body" />);
    const c = screen.getByLabelText('a').className;
    expect(c).toContain('bg-transparent');
    expect(c).not.toMatch(/border|bg-field|px-|min-h/);
    expect(c).toContain('outline-none');
  });

  it('a leading icon sits inside the field, which keeps its fill and outline', () => {
    const { container } = render(<TextField aria-label="a" leading={<svg data-testid="i" />} className="w-40" />);
    const input = screen.getByLabelText('a');
    expect(input.className).toContain('border-control-edge');
    expect(input.className).toContain('ps-3xl');
    expect(container.firstElementChild!.className).toContain('w-40');
    expect(container.querySelector('[aria-hidden]')!.contains(screen.getByTestId('i'))).toBe(true);
  });
});
