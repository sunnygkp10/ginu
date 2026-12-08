import {MemoryRouter} from 'react-router-dom';
import {act, fireEvent, screen, within} from '@testing-library/react';
import {beforeEach, expect, test} from 'vitest';
import {renderWithProviders as render} from '../../testUtils';
import {AppearanceGroup, ThemePicker} from './Appearance';
import {useView} from '../../store/view';
import {BASE_ACCENTS, ACCENT_LABEL, THEMES} from '../../themes/catalog';

beforeEach(() => { useView.getState().set({theme:'dark-iris',zoom:1,motion:'system',navLabels:true}); localStorage.clear(); });
const base = () => within(screen.getByRole('radiogroup',{name:'Base'}));
const accent = () => within(screen.getByRole('radiogroup',{name:'Accent'}));
const stored = () => JSON.parse(localStorage.getItem('vori.view.v1')!).theme;

test('three base cards (System, Light, Dark) and six accent swatches, each a native labelled radio', () => {
  render(<ThemePicker />);
  expect(base().getAllByRole('radio').map((r) => r.getAttribute('value'))).toEqual(['system','light','dark']);
  expect(accent().getAllByRole('radio').map((r) => r.getAttribute('value'))).toEqual([...BASE_ACCENTS]);
  for (const a of BASE_ACCENTS) expect(accent().getByRole('radio',{name:ACCENT_LABEL[a]})).toBeInTheDocument();
  expect(base().getByRole('radio',{name:'Dark'})).toBeChecked();
  expect(accent().getByRole('radio',{name:'Iris'})).toBeChecked();
});
test('there is no warm or paper base, and the old filters and Gradient switch are gone', () => {
  render(<MemoryRouter><AppearanceGroup /></MemoryRouter>);
  expect(screen.queryByRole('radio',{name:/paper|warm/i})).toBeNull();
  expect(screen.queryByRole('switch',{name:'Gradient'})).toBeNull();
  expect(screen.queryByRole('group',{name:'Filter themes'})).toBeNull();
  expect(screen.queryByRole('group',{name:'Filter by colour'})).toBeNull();
  expect(screen.queryByRole('switch',{name:'Follow device light/dark'})).toBeNull();
});
test('picking a base keeps the accent, and picking an accent keeps the base', () => {
  render(<ThemePicker />);
  fireEvent.click(accent().getByRole('radio',{name:'Rose'}));
  expect(useView.getState().theme).toBe('dark-rose');
  fireEvent.click(base().getByRole('radio',{name:'Light'}));
  expect(useView.getState().theme).toBe('light-rose');
  expect(document.documentElement.dataset.theme).toBe('light-rose');
  fireEvent.click(accent().getByRole('radio',{name:'Teal'}));
  expect(useView.getState().theme).toBe('light-teal');
  expect(stored()).toBe('light-teal');
  expect(JSON.parse(localStorage.getItem('vori.view.v1')!).zoom).toBe(1);
});
test('System stores system:<accent>, so the device keeps choosing the half, and an accent pick keeps following', () => {
  const {container} = render(<ThemePicker />);
  fireEvent.click(accent().getByRole('radio',{name:'Sky'}));
  fireEvent.click(base().getByRole('radio',{name:'System'}));
  expect(useView.getState().theme).toBe('system:sky');
  expect(base().getByRole('radio',{name:'System'})).toBeChecked();
  expect(accent().getByRole('radio',{name:'Sky'})).toBeChecked();
  fireEvent.click(accent().getByRole('radio',{name:'Ember'}));
  expect(useView.getState().theme).toBe('system:ember');
  expect(container.querySelectorAll('[data-theme="system"]')).toHaveLength(0);
  expect(THEMES[useView.getState().resolvedTheme].accent).toBe('ember');
});
test('arrow keys move within the base group only, wrapping at the ends, and leave the accent alone', () => {
  render(<ThemePicker />);
  fireEvent.keyDown(base().getByRole('radio',{name:'Dark'}), {key:'ArrowRight'});
  expect(useView.getState().theme).toBe('system:iris');
  fireEvent.keyDown(base().getByRole('radio',{name:'System'}), {key:'ArrowRight'});
  expect(useView.getState().theme).toBe('light-iris');
  fireEvent.keyDown(base().getByRole('radio',{name:'Light'}), {key:'ArrowLeft'});
  expect(useView.getState().theme).toBe('system:iris');
  fireEvent.keyDown(base().getByRole('radio',{name:'System'}), {key:'ArrowUp'});
  expect(useView.getState().theme).toBe('dark-iris');
});
test('arrow keys move within the accent group only, wrapping at the ends, and leave the base alone', () => {
  useView.getState().set({theme:'light-iris'});
  render(<ThemePicker />);
  fireEvent.keyDown(accent().getByRole('radio',{name:'Iris'}), {key:'ArrowRight'});
  expect(useView.getState().theme).toBe('light-sky');
  fireEvent.keyDown(accent().getByRole('radio',{name:'Sky'}), {key:'ArrowDown'});
  expect(useView.getState().theme).toBe('light-teal');
  fireEvent.keyDown(accent().getByRole('radio',{name:'Teal'}), {key:'ArrowLeft'});
  fireEvent.keyDown(accent().getByRole('radio',{name:'Sky'}), {key:'ArrowLeft'});
  expect(useView.getState().theme).toBe('light-iris');
  fireEvent.keyDown(accent().getByRole('radio',{name:'Iris'}), {key:'ArrowLeft'});
  expect(useView.getState().theme).toBe('light-graphite');
  fireEvent.keyDown(accent().getByRole('radio',{name:'Graphite'}), {key:'Tab'});
  expect(useView.getState().theme).toBe('light-graphite');
  // the base it started on is kept, dark as well as light, and System keeps following
  act(() => useView.getState().set({theme:'dark-sky'}));
  fireEvent.keyDown(accent().getByRole('radio',{name:'Sky'}), {key:'ArrowRight'});
  expect(useView.getState().theme).toBe('dark-teal');
  act(() => useView.getState().set({theme:'system:teal'}));
  fireEvent.keyDown(accent().getByRole('radio',{name:'Teal'}), {key:'ArrowRight'});
  expect(useView.getState().theme).toBe('system:ember');
});
test('a theme migrated from a retired id shows as the right base and accent', () => {
  useView.getState().set({theme:'light-ember'}); // what `paper` becomes
  render(<ThemePicker />);
  expect(base().getByRole('radio',{name:'Light'})).toBeChecked();
  expect(accent().getByRole('radio',{name:'Ember'})).toBeChecked();
});
test('text size is a slider, 85% to 130% in 1% steps, that drives the type scale', () => {
  render(<MemoryRouter><AppearanceGroup /></MemoryRouter>);
  const slider = screen.getByRole('slider',{name:'Text size'}) as HTMLInputElement;
  expect([slider.min, slider.max, slider.step]).toEqual(['0.85','1.3','0.01']);
  expect(slider.value).toBe('1');
  fireEvent.change(slider, {target:{value:'1.15'}});
  expect(useView.getState().zoom).toBe(1.15);
  expect(document.documentElement.style.getPropertyValue('--type-scale')).toBe('1.15');
  expect(screen.getByText('115%')).toBeInTheDocument();
  expect(JSON.parse(localStorage.getItem('vori.view.v1')!).zoom).toBe(1.15);
});
test('there is no frosted overlays row, and motion defaults to following the device', () => {
  render(<MemoryRouter><AppearanceGroup /></MemoryRouter>);
  expect(screen.queryByText('Frosted overlays')).toBeNull();
  expect(screen.getByRole('radio',{name:'Follow device'})).toBeChecked();
  fireEvent.click(screen.getByRole('radio',{name:'Always reduce'}));
  expect(useView.getState().motion).toBe('reduce');
  expect(document.documentElement.dataset.motion).toBe('reduce');
});
test('each font shows a live sample', () => {
  render(<MemoryRouter><AppearanceGroup /></MemoryRouter>);
  expect(screen.getByText(/Ask, and I’ll get on with it/).className).toContain('font-sans');
  expect(screen.getByText(/task\/appearance/).className).toContain('font-mono');
});
test('Show labels defaults on and switches the side nav to icons only', () => {
  render(<MemoryRouter><AppearanceGroup /></MemoryRouter>);
  expect(screen.getByRole('radio',{name:'Show labels On'})).toBeChecked();
  fireEvent.click(screen.getByRole('radio',{name:'Show labels Off'}));
  expect(useView.getState().navLabels).toBe(false);
  fireEvent.click(screen.getByRole('radio',{name:'Show labels On'}));
  expect(useView.getState().navLabels).toBe(true);
});
