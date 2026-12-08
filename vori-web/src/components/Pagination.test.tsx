import { fireEvent, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { Pagination } from './Pagination';

describe('Pagination', () => {
  it('is hidden when everything fits on the smallest page', () => {
    const { container } = render(<Pagination page={1} pageSize={25} total={10} onPage={() => {}} />);
    expect(container).toBeEmptyDOMElement();
  });

  it('says the range and total, with no numbered page buttons', () => {
    render(<Pagination page={2} pageSize={25} total={143} onPage={() => {}} />);
    expect(screen.getByText('26–50 of 143')).toBeInTheDocument();
    expect(screen.getByRole('navigation', { name: 'Pagination' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /^\d+$/ })).toBeNull();
  });

  it('disables first and previous on page one, and moves forward', () => {
    const onPage = vi.fn();
    render(<Pagination page={1} pageSize={25} total={143} onPage={onPage} />);
    expect(screen.getByRole('button', { name: 'First page' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Previous page' })).toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: 'Next page' }));
    expect(onPage).toHaveBeenCalledWith(2);
    fireEvent.click(screen.getByRole('button', { name: 'Last page' }));
    expect(onPage).toHaveBeenLastCalledWith(6);
  });

  it('disables next and last on the final page, and clips the range to the total', () => {
    const onPage = vi.fn();
    render(<Pagination page={6} pageSize={25} total={143} onPage={onPage} />);
    expect(screen.getByText('126–143 of 143')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Next page' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Last page' })).toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: 'First page' }));
    expect(onPage).toHaveBeenCalledWith(1);
  });

  it('reports a new page size through the rows-per-page select', async () => {
    const onPageSize = vi.fn();
    render(<Pagination page={1} pageSize={25} total={143} onPage={() => {}} onPageSize={onPageSize} />);
    await userEvent.click(screen.getByRole('combobox', { name: 'Rows per page' }));
    await userEvent.click(screen.getByRole('option', { name: '50' }));
    expect(onPageSize).toHaveBeenCalledWith(50);
  });
});
