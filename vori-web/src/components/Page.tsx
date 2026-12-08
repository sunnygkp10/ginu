import { forwardRef, type HTMLAttributes } from 'react';
import { Sheet } from './Sheet';
import { PageHeader, type PageHeaderProps } from './PageHeader';

/**
 * The root of a full-width page, and the one `sheet` it paints (design
 * system §4.1: a page is a single sheet on the base, its cards raised on it).
 * The padding every page shares
 * (`p-lg`, then `md:px-2xl md:py-xl` from the medium breakpoint up), a column
 * with a gap, and `h-full min-w-0` so it fills its pane and can shrink.
 *
 * `gap` is one of two steps: `default` (`gap-lg`) or `loose` (`gap-xl`, for
 * Settings groups and onboarding). `scroll` adds `overflow-y-auto` when the
 * page itself is what scrolls. `natural` drops `h-full` for a page that is
 * only the content of a wrapper that already sizes it.
 *
 * `header` renders the shared PageHeader first (title from the breadcrumb).
 *
 * `className` is for what is genuinely this page's own (`relative`,
 * `min-h-0`, a hook class); never for padding or gap. A split layout whose
 * padding lives in its own CSS (Shell, Work) is not a Page.
 */
export type PageGap = 'default' | 'loose';

const GAP: Record<PageGap, string> = { default: 'gap-lg', loose: 'gap-xl' };

export const Page = forwardRef<HTMLElement, {
  gap?: PageGap;
  scroll?: boolean;
  natural?: boolean;
  /** the page's header (description, info icon, one action); the title is the
   *  breadcrumb unless `header.children` names the page. Omit for a page that
   *  draws its own top. */
  header?: PageHeaderProps;
} & HTMLAttributes<HTMLElement>>(function Page(
  { gap = 'default', scroll = false, natural = false, header, className = '', children, ...rest }, ref,
) {
  const cls = `page-voice-inset ${natural ? '' : 'h-full '}min-w-0 flex flex-col ${GAP[gap]} p-lg md:px-2xl md:py-xl${scroll ? ' overflow-y-auto' : ''} ${className}`.trim();
  return <Sheet ref={ref} level="sheet" {...rest} className={cls}>{header && <PageHeader {...header} />}{children}</Sheet>;
});
