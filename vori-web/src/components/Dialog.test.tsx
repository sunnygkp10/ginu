import { act, fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, test, vi } from 'vitest';
import { Dialog, DIALOG_SIZE, type DialogSize } from './Dialog';

describe('Dialog', () => {
  test('renders title, body and footer, and names itself from the title', () => {
    render(<Dialog open onClose={() => {}} title="Delete it?" footer={<button>Go</button>}><p>body text</p></Dialog>);
    expect(screen.getByRole('heading', { name: 'Delete it?' })).toBeTruthy();
    expect(screen.getByText('body text')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Go' })).toBeTruthy();
    expect(screen.getByRole('dialog').getAttribute('aria-label')).toBe('Delete it?');
  });

  test('an explicit ariaLabel wins over the title', () => {
    render(<Dialog open onClose={() => {}} title="Visible" ariaLabel="Spoken">x</Dialog>);
    expect(screen.getByRole('dialog').getAttribute('aria-label')).toBe('Spoken');
  });

  test.each(Object.entries({ sm: 'max-w-[400px]', md: 'max-w-[560px]', lg: 'max-w-[880px]' }))(
    'size %s maps to %s', (size, cls) => {
      expect(DIALOG_SIZE[size as DialogSize]).toBe(cls);
      render(<Dialog open onClose={() => {}} size={size as DialogSize}>x</Dialog>);
      const box = screen.getByRole('dialog');
      expect(box.className).toContain(cls);
      expect(box.className).toContain('bg-overlay');
      expect(box.className).toContain('rounded-sheet');
      expect(box.className).toContain('md:max-h-[85vh]');
    });

  test('tall takes the full 85% height; without it the box sizes to its content', () => {
    const { rerender } = render(<Dialog open onClose={() => {}} size="lg" tall>x</Dialog>);
    expect(screen.getByRole('dialog').className).toContain('md:h-[85vh]');
    rerender(<Dialog open onClose={() => {}} size="lg">x</Dialog>);
    expect(screen.getByRole('dialog').className).not.toContain('md:h-[85vh]');
  });

  test('defaults to md', () => {
    render(<Dialog open onClose={() => {}}>x</Dialog>);
    expect(screen.getByRole('dialog').className).toContain('max-w-[560px]');
  });

  test('has the three zones, and the body is the only one that scrolls', () => {
    render(<Dialog open onClose={() => {}} title="T" footer={<button>Go</button>}>body</Dialog>);
    const zone = (z: string) => screen.getByRole('dialog').querySelector(`[data-dialog-zone="${z}"]`) as HTMLElement;
    expect(zone('header').textContent).toContain('T');
    expect(zone('body').textContent).toBe('body');
    expect(zone('footer').textContent).toBe('Go');
    expect(zone('body').className).toContain('overflow-y-auto');
    expect(zone('header').className).not.toContain('overflow');
    expect(zone('footer').className).not.toContain('overflow');
    // the bands are parted from the body by the row divider
    expect(screen.getByRole('dialog').querySelectorAll('[data-divider="row"]').length).toBe(2);
  });

  test('without a footer there is no footer band', () => {
    render(<Dialog open onClose={() => {}} title="T">body</Dialog>);
    expect(screen.getByRole('dialog').querySelector('[data-dialog-zone="footer"]')).toBeNull();
  });

  test('the close icon closes', () => {
    const onClose = vi.fn();
    render(<Dialog open onClose={onClose} title="T">x</Dialog>);
    fireEvent.click(screen.getByRole('button', { name: 'close' }));
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  test('md and lg are the phone sheet, sm stays a card', () => {
    const { rerender } = render(<Dialog open onClose={() => {}} size="sm">x</Dialog>);
    expect(screen.getByRole('dialog').className).not.toContain('max-md:h-full');
    rerender(<Dialog open onClose={() => {}} size="md">x</Dialog>);
    expect(screen.getByRole('dialog').className).toContain('max-md:h-full');
    rerender(<Dialog open onClose={() => {}} size="lg">x</Dialog>);
    expect(screen.getByRole('dialog').className).toContain('max-md:h-full');
  });

  test('the header is the drag handle', () => {
    render(<Dialog open onClose={() => {}} title="T">x</Dialog>);
    expect(screen.getByRole('dialog').querySelector('[data-dialog-zone="header"]')!.hasAttribute('data-drag-handle')).toBe(true);
  });

  test('a className cannot set a surface: the box takes none', () => {
    // there is no dialogClassName prop; a stray one is a type error and is ignored at runtime
    // @ts-expect-error not a prop
    render(<Dialog open onClose={() => {}} dialogClassName="p-0 w-10">x</Dialog>);
    const cls = screen.getByRole('dialog').className;
    expect(cls).not.toContain('w-10');
  });

  test('a scrim click closes; a click inside does not', () => {
    const onClose = vi.fn();
    render(<Dialog open onClose={onClose}><p>inside</p></Dialog>);
    fireEvent.click(screen.getByText('inside'));
    expect(onClose).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('dialog').parentElement!);
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  test('unmounts once closed', async () => {
    const { rerender } = render(<Dialog open onClose={() => {}}>x</Dialog>);
    expect(screen.queryByRole('dialog')).toBeTruthy();
    rerender(<Dialog open={false} onClose={() => {}}>x</Dialog>);
    await act(async () => { await new Promise((r) => setTimeout(r, 400)); });
    expect(screen.queryByRole('dialog')).toBeNull();
  });
});
