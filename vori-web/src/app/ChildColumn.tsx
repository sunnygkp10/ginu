import { ReactNode, forwardRef } from 'react';
import { useFloatingMarker } from './useFloatingMarker';
import { ROW_RULE } from '../components/Divider';

interface ChildColumnProps {
  section: string;
  label: string;
  activeKey?: string;
  onKeyDown?: (e: React.KeyboardEvent) => void;
  markerDeps?: unknown[];
  instant?: boolean;
  className?: string;
  children: ReactNode;
}

export const ChildColumn = forwardRef<HTMLDivElement, ChildColumnProps>(function ChildColumn(
  {
    label,
    activeKey,
    onKeyDown,
    markerDeps = [],
    instant = false,
    className = '',
    children,
  },
  ref,
) {
  const bar = useFloatingMarker(activeKey, markerDeps, instant);

  return (
    <div
      ref={ref}
      role="navigation"
      aria-label={label}
      onKeyDown={onKeyDown}
      className={`vori-child-nav relative shrink-0 gap-3xs overflow-x-auto ${ROW_RULE.below} md:flex md:h-full md:w-full md:flex-col md:overflow-y-auto md:after:hidden md:py-sm ${className}`}
    >
      <span className="hidden md:contents">{bar.node}</span>
      {children}
    </div>
  );
});
