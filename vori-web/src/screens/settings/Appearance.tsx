/** Appearance: the theme is one setting shared by every screen on this
 *  install (store/themeSync.ts), the rest is device-local. Previews inherit the actual palette files;
 *  two radio groups (base, accent) with arrow-key navigation inside each. */

import { SectionHeader } from '../../components/Header';
import { useEffect, useState, type KeyboardEvent, type ReactNode } from 'react';
import { Slider } from '../../components/Slider';
import { osReducedMotion, OS_REDUCED_QUERY } from '../../app/reducedMotion';
import { Monitor, Orbit, Rows3 } from 'lucide-react';
import { ErrorBoundary } from '../../components/ErrorBoundary';
import { InfoIcon } from '../../infopanel/InfoIcon';
import { EDITORS } from '../../app/editorLinks';
import { followAccent, useView, ZOOM_MAX, ZOOM_MIN, ZOOM_STEP, migrateZoom } from '../../store/view';
import { ACCENT_LABEL, BASE_ACCENTS, THEMES, systemPref, themeId, type Accent, type Base } from '../../themes/catalog';
import { GroupPage } from './shared';
import { ICON } from '../../components/icons'
import { ROW_RULE } from '../../components/Divider';

function AppearanceSection({ title, note, children }: {
  title: string; note: string; children: ReactNode;
}) {
  return (
    <section className="min-w-0 space-y-lg">
      <div className="space-y-2xs">
        <SectionHeader>{title}</SectionHeader>
        <p className="text-body text-fg-muted">{note}</p>
      </div>
      <ErrorBoundary surface={title} compact>{children}</ErrorBoundary>
    </section>
  );
}

type BaseChoice = 'system' | Base;
const BASE_CHOICES: readonly { id: BaseChoice; name: string; description: string }[] = [
  { id: 'system', name: 'System', description: 'Follows your device' },
  { id: 'light', name: 'Light', description: 'Near-white · white sheets' },
  { id: 'dark', name: 'Dark', description: 'Near-black · soft steps' },
];

/** Left/right/up/down move the choice inside one radio group and focus it,
 *  wrapping at the ends, the same in every browser. */
function arrowKeys<T>(items: readonly T[], index: number, choose: (item: T) => void) {
  return (event: KeyboardEvent<HTMLInputElement>) => {
    const step = event.key === 'ArrowRight' || event.key === 'ArrowDown' ? 1
      : event.key === 'ArrowLeft' || event.key === 'ArrowUp' ? -1 : 0;
    if (!step) return;
    event.preventDefault();
    const next = (index + step + items.length) % items.length;
    choose(items[next]);
    const group = event.currentTarget.closest('[role="radiogroup"]');
    requestAnimationFrame(() => group?.querySelectorAll<HTMLInputElement>('input[type="radio"]')[next]?.focus());
  };
}

function Preview({ theme }: { theme: string }) {
  return (
    <div data-theme={theme} aria-hidden="true" className="flex h-full min-w-0 flex-1 gap-sm bg-bg p-md text-fg">
      <span className="w-3 shrink-0 rounded-sm bg-raised" />
      <div className="flex min-w-0 flex-1 flex-col gap-sm rounded-sm bg-raised p-sm">
        <span className="h-1 w-3/5 rounded-pill bg-fg" />
        <span className="h-1 w-4/5 rounded-pill bg-fg-muted" />
        <span className="h-1 w-2/5 rounded-pill bg-fg-muted" />
        <span className="mt-auto h-1 w-1/3 rounded-pill bg-accent-fill" />
      </div>
    </div>
  );
}

/** Settings > Appearance > Theme: one of three bases and one of six accents.
 *  The stored value is one id (`dark-iris`, or `system:iris` to follow the
 *  device), so picking either half rewrites it keeping the other. */
export function ThemePicker() {
  const theme = useView((s) => s.theme);
  const resolvedTheme = useView((s) => s.resolvedTheme);
  const set = useView((s) => s.set);
  const accent: Accent = followAccent(theme) ?? THEMES[resolvedTheme].accent;
  const base: BaseChoice = followAccent(theme) !== null ? 'system' : THEMES[resolvedTheme].mode;
  const mode = THEMES[resolvedTheme].mode;
  const pick = (choice: BaseChoice, withAccent: Accent) =>
    set({ theme: choice === 'system' ? systemPref(withAccent) : themeId(choice, withAccent) });
  const row = 'relative flex min-w-0 cursor-pointer flex-col overflow-hidden rounded-md border transition-colors duration-micro focus-within:outline focus-within:outline-2 focus-within:outline-offset-2 focus-within:outline-focus';
  return (
    <div className="min-w-0 space-y-2xl">
      <fieldset className="min-w-0">
        <legend className="sr-only">Base</legend>
        <div role="radiogroup" aria-label="Base" className="grid grid-cols-[repeat(auto-fit,minmax(min(100%,14rem),1fr))] gap-md">
          {BASE_CHOICES.map((choice, index) => {
            const selected = base === choice.id;
            return (
              <label key={choice.id} className={`${row} ${selected ? 'border-accent bg-raised' : 'border-edge hover:border-line'}`}>
                <input type="radio" name="theme-base" value={choice.id} checked={selected} aria-label={choice.name}
                  tabIndex={selected ? 0 : -1}
                  onChange={() => pick(choice.id, accent)}
                  onKeyDown={arrowKeys(BASE_CHOICES, index, (next) => pick(next.id, accent))}
                  className="sr-only" />
                <div className={`relative flex h-24 ${ROW_RULE.below}`}>
                  {choice.id === 'system' ? (
                    <>
                      <Preview theme={themeId('light', accent)} />
                      <Preview theme={themeId('dark', accent)} />
                      <span className="absolute right-2 top-2 flex h-5 w-5 items-center justify-center rounded-pill border border-edge bg-raised text-fg-muted">
                        <Monitor size={ICON.micro} strokeWidth={2} aria-hidden="true" />
                      </span>
                    </>
                  ) : <Preview theme={themeId(choice.id, accent)} />}
                </div>
                <div className="flex items-start justify-between gap-md p-lg">
                  <div className="min-w-0 space-y-2xs">
                    <span className="block text-subhead text-fg">{choice.name}</span>
                    <span className="block text-body text-fg-muted">{choice.description}</span>
                  </div>
                  <span aria-hidden="true" className={`mt-3xs flex h-5 w-5 shrink-0 items-center justify-center rounded-pill border ${selected ? 'border-accent' : 'border-control-edge'}`}>
                    {selected && <span className="h-2 w-2 rounded-pill bg-accent-fill" />}
                  </span>
                </div>
              </label>
            );
          })}
        </div>
      </fieldset>
      <fieldset className="min-w-0 space-y-md">
        <legend className="block text-subhead text-fg">Accent</legend>
        <p className="text-body text-fg-muted">One colour for selection, links, focus and your side of the conversation. State colours never change.</p>
        <div role="radiogroup" aria-label="Accent" className="flex flex-wrap gap-xs">
          {BASE_ACCENTS.map((name, index) => {
            const selected = accent === name;
            return (
              <label key={name} className={`flex min-h-11 cursor-pointer flex-col items-center gap-2xs rounded-md px-md py-sm text-body transition-colors duration-micro focus-within:outline focus-within:outline-2 focus-within:outline-offset-2 focus-within:outline-focus ${selected ? 'bg-raised text-fg' : 'text-fg-muted hover:text-fg'}`}>
                <input type="radio" name="theme-accent" value={name} checked={selected} aria-label={ACCENT_LABEL[name]}
                  tabIndex={selected ? 0 : -1}
                  onChange={() => pick(base, name)}
                  onKeyDown={arrowKeys(BASE_ACCENTS, index, (next) => pick(base, next))}
                  className="sr-only" />
                <span aria-hidden="true" className={`flex h-8 w-8 items-center justify-center rounded-pill ${selected ? 'ring-2 ring-accent' : ''}`}>
                  <span data-theme={themeId(mode, name)} className="h-6 w-6 rounded-pill bg-accent-fill" />
                </span>
                {ACCENT_LABEL[name]}
              </label>
            );
          })}
        </div>
      </fieldset>
    </div>
  );
}

function useReducedMotion() {
  const [reduced, setReduced] = useState(() => osReducedMotion());
  useEffect(() => {
    const query = matchMedia(OS_REDUCED_QUERY);
    const update = () => setReduced(query.matches);
    update();
    query.addEventListener('change', update);
    return () => query.removeEventListener('change', update);
  }, []);
  return reduced;
}

export function AppearanceGroup() {
  const livingMark = useView((s) => s.livingMark);
  const editor = useView((s) => s.editor);
  const zoom = useView((s) => s.zoom);
  const motion = useView((s) => s.motion);
  const navLabels = useView((s) => s.navLabels);
  const set = useView((s) => s.set);
  const osReduced = useReducedMotion();
  const reduced = motion === 'reduce' || osReduced;
  const choice = 'relative flex min-h-11 cursor-pointer items-center justify-center rounded-sm border px-2xs py-sm text-body transition-colors duration-micro focus-within:outline focus-within:outline-2 focus-within:outline-offset-2 focus-within:outline-focus';
  const selected = 'border-accent bg-raised text-fg';
  const idle = 'border-edge text-fg-muted hover:border-line';
  return (
    <GroupPage icon={<InfoIcon surface="appearance" />}
               description="Choose your theme, find your reading size, and settle in. The theme is shared; the rest is saved on this device.">
      <div className="space-y-3xl pb-[96px]">

        <AppearanceSection title="Theme" note="Pick a base and an accent. They apply on every screen connected to this computer.">
          <ThemePicker />
        </AppearanceSection>

        <div className={`grid grid-cols-[repeat(auto-fit,minmax(min(100%,22rem),1fr))] gap-3xl pt-2xl ${ROW_RULE.above}`}>
          <AppearanceSection title="Text size" note="One scale for conversations, controls, and headings.">
            <div className="space-y-sm">
              <div className="flex items-center justify-between gap-md">
                <span className="text-body text-fg-muted">Smaller</span>
                <span className="font-mono text-body text-fg" aria-hidden="true">{Math.round(zoom * 100)}%</span>
                <span className="text-body text-fg-muted">Larger</span>
              </div>
              <Slider label="Text size" value={zoom} min={ZOOM_MIN} max={ZOOM_MAX} step={ZOOM_STEP}
                format={(v) => `${Math.round(v * 100)}%`}
                onChange={(v) => set({ zoom: migrateZoom(v) })} />
            </div>
            <div className="space-y-sm border-l-2 border-line py-2xs pl-lg" data-testid="type-preview">
              <p className="text-subhead text-fg">A little room to think.</p>
              <p className="text-body text-fg-muted">This is how your conversations will read: I checked the three failing tests, and two are the same stale fixture. Want me to fix that one first?</p>
              <p className="font-mono text-label uppercase text-fg-muted">Headings · body · labels</p>
            </div>
          </AppearanceSection>

          <AppearanceSection title="Living mark" note="The view of running tasks on Home.">
            <fieldset>
              <legend className="sr-only">Living mark</legend>
              <div className="grid grid-cols-2 gap-md">
                {(['orbital', 'rack'] as const).map((form) => {
                  const Icon = form === 'orbital' ? Orbit : Rows3;
                  return (
                    <label key={form} className={`${choice} flex-col gap-sm px-md py-lg ${livingMark === form ? selected : idle}`}>
                      <input type="radio" name="living-mark" value={form} checked={livingMark === form}
                        aria-label={form === 'orbital' ? 'Orbital' : 'Rack'}
                        onChange={() => set({ livingMark: form })} className="sr-only" />
                      <Icon size={28} strokeWidth={1.25} aria-hidden="true" />
                      <span>{form === 'orbital' ? 'Orbital' : 'Rack'}</span>
                      <span className="text-center text-body text-fg-muted">{form === 'orbital' ? 'Spread tasks out' : 'Keep tasks compact'}</span>
                    </label>
                  );
                })}
              </div>
            </fieldset>
          </AppearanceSection>

          <AppearanceSection title="Editor" note="Where file links open. None shows plain text.">
            <fieldset>
              <legend className="sr-only">Editor</legend>
              <div className="grid grid-cols-2 gap-md">
                {EDITORS.map((e) => (
                  <label key={e.id} className={`${choice} ${editor === e.id ? selected : idle}`}>
                    <input type="radio" name="editor" value={e.id} checked={editor === e.id}
                      onChange={() => set({ editor: e.id })} className="sr-only" />
                    {e.label}
                  </label>
                ))}
              </div>
            </fieldset>
          </AppearanceSection>
        </div>

        <div className={`grid grid-cols-[repeat(auto-fit,minmax(min(100%,22rem),1fr))] gap-3xl pt-2xl ${ROW_RULE.above}`}>
          <AppearanceSection title="Fonts" note="Built into every theme.">
            <dl className="space-y-md text-body">
              <div className="space-y-2xs">
                <dt className="flex flex-wrap justify-between gap-sm text-fg-muted"><span>Interface</span><span className="text-fg">Lexend</span></dt>
                <dd className="font-sans text-subhead text-fg">Ask, and I’ll get on with it.</dd>
              </div>
              <div className="space-y-2xs">
                <dt className="flex flex-wrap justify-between gap-sm text-fg-muted"><span>Data &amp; code</span><span className="font-mono text-fg">IBM Plex Mono</span></dt>
                <dd className="font-mono text-subhead text-fg">task/appearance · 0123 · {'{ ok }'}</dd>
              </div>
            </dl>
          </AppearanceSection>
          <AppearanceSection title="Show labels" note="The names under the icons in the side navigation. Off keeps icons only; hover or focus an icon to see its name. The phone’s bottom bar always keeps its labels.">
            <fieldset>
              <legend className="sr-only">Show labels</legend>
              <div className="grid grid-cols-2 gap-md">
                {([[true, 'On'], [false, 'Off']] as const).map(([id, name]) => (
                  <label key={name} className={`${choice} ${navLabels === id ? selected : idle}`}>
                    <input type="radio" name="nav-labels" value={name} checked={navLabels === id}
                      aria-label={`Show labels ${name}`}
                      onChange={() => set({ navLabels: id })} className="sr-only" />
                    {name}
                  </label>
                ))}
              </div>
            </fieldset>
          </AppearanceSection>
          <AppearanceSection title="Motion" note="Follows your device’s reduced motion setting. Change it only if you want it the other way.">
            <fieldset>
              <legend className="sr-only">Motion</legend>
              <div className="grid grid-cols-2 gap-md">
                {([['system', 'Follow device'], ['reduce', 'Always reduce']] as const).map(([id, name]) => (
                  <label key={id} className={`${choice} ${motion === id ? selected : idle}`}>
                    <input type="radio" name="motion" value={id} checked={motion === id}
                      onChange={() => set({ motion: id })} className="sr-only" />
                    {name}
                  </label>
                ))}
              </div>
            </fieldset>
            <div className="space-y-2xs text-body" role="status">
              <p className="text-fg">Reduced motion {reduced ? 'on' : 'off'}</p>
              <p className="text-fg-muted">{motion === 'reduce' ? 'Movement is off, whatever your device says.' : osReduced ? 'Your device asks for reduced motion, so movement is off.' : 'Your device allows motion, so animations play.'}</p>
            </div>
          </AppearanceSection>
        </div>
      </div>
    </GroupPage>
  );
}
