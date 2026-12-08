/**
 * FIELD COMPONENTS (design-system phase 6): `TextField`, `TextArea`.
 * A screen may not style a text input or textarea itself; it renders one of
 * these (single choice is `Dropdown`; there is no native `<select>`). They own the control's look: 4px radius (`--radius-control`),
 * `--control-edge` outline, `bg-field` (the fill follows the surface level), body text, a min-height from the control-height
 * tokens by `size` (same three names as `Button`; default `compact`), 50%
 * opacity when disabled, and FOCUS. No `outline-none` anywhere: the global
 * `:focus-visible` rule in index.css draws the ring, so every field focuses
 * the same way.
 *
 * With no `label`, `hint` or `error` a field renders the bare control and
 * `className` lays it out (width, flex). With any of them it renders inside a
 * labelled wrapper and `className` lays out the wrapper. An error carries an
 * icon and the text, never colour alone, and sets `aria-invalid` +
 * `aria-describedby` on the control.
 *
 * Known remainder, deliberately NOT covered:
 *  - checkbox, radio, range and file inputs;
 *  - TimeDuration's digits and the conversation composer (`Draft.tsx`),
 *    which live in this folder and are special controls.
 * Search, find and filter boxes are all `<SearchField>`: bordered in content,
 * `embedded` in a header or find bar (no ring; see index.css). Other borderless
 * inputs inside a container that draws their chrome (an inline rename, the
 * passcode capture) are `<TextField bare>`. `scripts/lint-fields.mjs` fails a
 * raw text `<input>`, `<textarea>` or `<select>` outside this folder.
 */

import { AlertCircle } from 'lucide-react';
import { forwardRef, useId } from 'react';
import type {
  InputHTMLAttributes, ReactNode, TextareaHTMLAttributes,
} from 'react';
import { MIN_H, type ControlSize } from './Button';
import { ICON } from './icons'

interface FieldChrome {
  label?: string;
  hint?: ReactNode;
  error?: ReactNode;
  size?: ControlSize;
  /** monospace value text, for ids, paths, commands and models */
  mono?: boolean;
  /** the quieter ink, for a value that is only the default */
  muted?: boolean;
}

interface TextFieldOwn {
  /** An icon drawn inside the field's left edge (a search glass). The field
   *  keeps its own fill and outline; the icon is positioned over it. */
  leading?: ReactNode;
  /** No chrome at all: no fill, outline, radius, padding or focus ring. For a
   *  text input whose surroundings already ARE the field and draw its focus
   *  (the search box in a pane header, the find bar, the passcode capture, an
   *  inline rename); a bare input with no such container is a bug. Skips the
   *  label/hint/error wrapper; `className` lays it out and names the text role. */
  bare?: boolean;
}

const CONTROL =
  'min-w-0 rounded-sm border border-control-edge bg-field px-sm py-xs text-body placeholder:text-fg-faint disabled:cursor-not-allowed disabled:opacity-50';

/** A control fills its row unless the caller sets a width, a flex size or a
 *  basis: Tailwind orders `w-full` after `w-32`, so the default cannot sit
 *  beside the caller's own sizing. */
const SIZED = /(^|\s)(w-|flex-|basis-)/;

export function controlClass(size: ControlSize, mono?: boolean, layout?: string, muted?: boolean) {
  const fill = layout && SIZED.test(layout) ? '' : ' w-full';
  const ink = muted ? ' text-fg-muted' : ' text-fg';
  return `${CONTROL}${fill}${ink} ${MIN_H[size]}${mono ? ' font-mono' : ''}${layout ? ` ${layout}` : ''}`;
}

/** Shared label / hint / error chrome. Renders `children` bare when none of
 *  the three is given. */
export function Field({ id, label, hint, error, className, children }: {
  id: string;
  label?: string;
  hint?: ReactNode;
  error?: ReactNode;
  className?: string;
  children: ReactNode;
}) {
  if (!label && !hint && !error) return <>{children}</>;
  return (
    <div className={`flex flex-col gap-2xs ${className ?? ''}`}>
      {label && (
        <label htmlFor={id} className="font-mono text-label uppercase text-fg-faint">{label}</label>
      )}
      {children}
      {hint && <span id={`${id}-hint`} className="text-body text-fg-faint">{hint}</span>}
      {error && (
        <span id={`${id}-error`} role="alert" className="flex items-start gap-xs text-body text-error">
          <AlertCircle size={ICON.inline} strokeWidth={1.5} aria-hidden className="mt-3xs shrink-0" />
          {error}
        </span>
      )}
    </div>
  );
}

function wiring(id: string, hint: ReactNode, error: ReactNode, given?: string) {
  const ids = [given, error ? `${id}-error` : '', hint ? `${id}-hint` : ''].filter(Boolean).join(' ');
  return {
    id,
    'aria-invalid': error ? true : undefined,
    'aria-describedby': ids || undefined,
  } as const;
}

export type TextFieldProps = FieldChrome & TextFieldOwn & Omit<InputHTMLAttributes<HTMLInputElement>, 'size'>;

const BARE =
  'min-w-0 bg-transparent outline-none placeholder:text-fg-faint disabled:cursor-not-allowed';

export const TextField = forwardRef<HTMLInputElement, TextFieldProps>(function TextField(
  { label, hint, error, size = 'compact', mono, muted, className, id, leading, bare, ...rest }, ref,
) {
  const auto = useId();
  const fid = id ?? auto;
  if (bare) {
    return (
      <input
        {...rest} ref={ref} id={fid}
        className={`${BARE} ${muted ? 'text-fg-muted' : 'text-fg'}${mono ? ' font-mono' : ''}${className ? ` ${className}` : ''}`}
      />
    );
  }
  const wrapped = !!(label || hint || error);
  // a leading icon wraps the control in a positioned box, so the box takes the layout
  const boxed = !!leading;
  const control = (
    <input
      {...rest} ref={ref}
      {...wiring(fid, hint, error, rest['aria-describedby'])}
      className={`${controlClass(size, mono, wrapped || boxed ? undefined : className, muted)}${boxed ? ' ps-3xl' : ''}`}
    />
  );
  const inner = boxed ? (
    <div className={`relative flex items-center ${wrapped ? '' : className ?? ''}`}>
      <span aria-hidden className="pointer-events-none absolute ms-sm flex text-fg-faint">{leading}</span>
      {control}
    </div>
  ) : control;
  return (
    <Field id={fid} label={label} hint={hint} error={error} className={className}>
      {inner}
    </Field>
  );
});

export type SearchFieldProps = TextFieldProps & {
  /** Borderless, inside a band that already shows focus (the global search
   *  header, the conversation find bar): no ring of its own, the band and the
   *  caret are the indication. Off (the default) it is a bordered field in
   *  content and takes the normal ring. The one place this is decided. */
  embedded?: boolean;
};

/** Every search, find and filter box in the app is a `SearchField`. Focus is
 *  decided here by `embedded`, never per instance: a plain `outline-none`
 *  utility loses to the global focus rule (index.css, `embedded`), so the
 *  suppression is a class rule and each caller just says `embedded`. */
export const SearchField = forwardRef<HTMLInputElement, SearchFieldProps>(function SearchField(
  { embedded, className, ...rest }, ref,
) {
  if (embedded) {
    return <TextField {...rest} ref={ref} bare className={`vori-embedded-field ${className ?? ''}`.trim()} />;
  }
  return <TextField {...rest} ref={ref} className={className} />;
});

export type TextAreaProps = FieldChrome & Omit<TextareaHTMLAttributes<HTMLTextAreaElement>, 'size'>;

export const TextArea = forwardRef<HTMLTextAreaElement, TextAreaProps>(function TextArea(
  { label, hint, error, size = 'compact', mono, muted, className, id, ...rest }, ref,
) {
  const auto = useId();
  const fid = id ?? auto;
  const wrapped = !!(label || hint || error);
  return (
    <Field id={fid} label={label} hint={hint} error={error} className={className}>
      <textarea
        {...rest} ref={ref}
        {...wiring(fid, hint, error, rest['aria-describedby'])}
        className={controlClass(size, mono, wrapped ? undefined : className, muted)}
      />
    </Field>
  );
});
