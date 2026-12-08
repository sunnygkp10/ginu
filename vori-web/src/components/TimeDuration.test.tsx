/**
 * The generic hours+minutes picker (remote-panel duration fix): the total
 * minutes is canonical, so a segment's own step/typed edit always resolves
 * through the same clamp — rollover and borrow are what that arithmetic
 * looks like, not separate carry logic.
 */
import { fireEvent, render, screen } from '@testing-library/react';
import { expect, test, vi } from 'vitest';
import { TimeDuration } from './TimeDuration';

const MIN = 30;   // 0h30m
const MAX = 720;  // 12h00m

function mount(totalMinutes: number, onChange = vi.fn()) {
  render(<TimeDuration id="Open" totalMinutes={totalMinutes} onChange={onChange} minMinutes={MIN} maxMinutes={MAX} />);
  return {
    onChange,
    hours: screen.getByRole('spinbutton', { name: 'Open hours' }),
    minutes: screen.getByRole('spinbutton', { name: 'Open minutes' }),
    incHours: screen.getByRole('button', { name: 'Increase Open hours' }),
    decHours: screen.getByRole('button', { name: 'Decrease Open hours' }),
    incMinutes: screen.getByRole('button', { name: 'Increase Open minutes' }),
    decMinutes: screen.getByRole('button', { name: 'Decrease Open minutes' }),
  };
}

test('renders hours and minutes derived from the total', () => {
  const { hours, minutes } = mount(125); // 2h05m
  expect(hours).toHaveValue('2');
  expect(minutes).toHaveValue('05');
  expect(hours).toHaveAttribute('aria-valuenow', '2');
  expect(minutes).toHaveAttribute('aria-valuenow', '5');
});

test('incrementing minutes past 59 rolls over into hours', () => {
  const { incMinutes, onChange } = mount(119); // 1h59m
  fireEvent.click(incMinutes);
  expect(onChange).toHaveBeenCalledWith(120); // 2h00m
});

test('decrementing minutes below 0 borrows an hour', () => {
  const { decMinutes, onChange } = mount(120); // 2h00m
  fireEvent.click(decMinutes);
  expect(onChange).toHaveBeenCalledWith(119); // 1h59m
});

test('incrementing hours adds 60 minutes to the total', () => {
  const { incHours, onChange } = mount(90); // 1h30m
  fireEvent.click(incHours);
  expect(onChange).toHaveBeenCalledWith(150); // 2h30m
});

test('decrementing hours subtracts 60 minutes from the total', () => {
  const { decHours, onChange } = mount(150); // 2h30m
  fireEvent.click(decHours);
  expect(onChange).toHaveBeenCalledWith(90); // 1h30m
});

test('clamps at the upper bound — minutes cannot push the total past the max', () => {
  const { incMinutes, onChange } = mount(MAX); // 12h00m, already at the ceiling
  fireEvent.click(incMinutes);
  expect(onChange).toHaveBeenCalledWith(MAX);
});

test('clamps at the upper bound — hours cannot push the total past the max', () => {
  const { incHours, onChange } = mount(700); // 11h40m
  fireEvent.click(incHours);
  expect(onChange).toHaveBeenCalledWith(MAX);
});

test('clamps at the lower bound — minutes cannot push the total below the min', () => {
  const { decMinutes, onChange } = mount(MIN); // 0h30m, already at the floor
  fireEvent.click(decMinutes);
  expect(onChange).toHaveBeenCalledWith(MIN);
});

test('clamps at the lower bound — hours cannot push the total below the min', () => {
  const { decHours, onChange } = mount(40); // 0h40m
  fireEvent.click(decHours);
  expect(onChange).toHaveBeenCalledWith(MIN);
});

test('the up/down arrow keys step the focused segment the same as its buttons', () => {
  const { minutes, onChange } = mount(119); // 1h59m, uncontrolled — each key event steps from the same fixed prop
  fireEvent.keyDown(minutes, { key: 'ArrowUp' });
  expect(onChange).toHaveBeenNthCalledWith(1, 120); // rolls over
  fireEvent.keyDown(minutes, { key: 'ArrowDown' });
  expect(onChange).toHaveBeenNthCalledWith(2, 118);
});

test('typing a minutes value past 59 rolls into hours on commit, clamped to the range', () => {
  const { minutes, onChange } = mount(90); // 1h30m
  fireEvent.change(minutes, { target: { value: '75' } }); // 1h + 75m = 135m
  fireEvent.blur(minutes);
  expect(onChange).toHaveBeenCalledWith(135);
});

test('typing an hours value recombines with the current minutes and clamps', () => {
  const { hours, onChange } = mount(90); // 1h30m
  fireEvent.change(hours, { target: { value: '20' } }); // 20h30m, over the 12h ceiling
  fireEvent.blur(hours);
  expect(onChange).toHaveBeenCalledWith(MAX);
});

test('Enter commits a typed segment the same as blur', () => {
  const { minutes, onChange } = mount(60); // 1h00m
  fireEvent.change(minutes, { target: { value: '15' } });
  fireEvent.keyDown(minutes, { key: 'Enter' });
  expect(onChange).toHaveBeenCalledWith(75);
});

test('disabled inert-ifies every control', () => {
  render(<TimeDuration id="Open" totalMinutes={90} onChange={vi.fn()} minMinutes={MIN} maxMinutes={MAX} disabled />);
  for (const el of screen.getAllByRole('spinbutton')) expect(el).toBeDisabled();
  for (const el of screen.getAllByRole('button')) expect(el).toBeDisabled();
});
