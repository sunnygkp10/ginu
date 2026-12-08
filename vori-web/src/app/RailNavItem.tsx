/**
 * The rail's one item shape (nav.tsx block 10o), pulled out so the bug
 * door at the bottom of the rail can be a real nav item instead of a
 * hand-restyled widget: same icon size, same hit area, same hover/active
 * treatment, same spacing as Home/Agents/Tasks… above it.
 */

import type { LucideIcon } from 'lucide-react';
import { ICON } from '../components/icons';
import { Tooltip } from '../components/Tooltip';
import { useView } from '../store/view';

export const RAIL_ITEM_CLASS =
  'flex flex-col items-center gap-2xs border-l-2 border-transparent px-2xs py-sm text-center transition';

export function railItemStyle(active: boolean): React.CSSProperties {
  return {
    background: active ? 'var(--accent-bg)' : 'transparent',
    color: active ? 'var(--fg)' : 'var(--fg-muted)',
    fontWeight: active ? 500 : 400,
  };
}

/** Settings > Appearance > Show labels, read by every rail item. */
export function useNavLabels(): boolean {
  return useView((s) => s.navLabels);
}

/** With labels off an icon is named by this tooltip (hover or keyboard focus);
 *  with them on, the label is the name and nothing is wrapped. */
export function RailTip({ label, extra, children }: { label: string; extra?: React.ReactNode; children: React.ReactElement }) {
  const labels = useNavLabels();
  if (labels && !extra) return children;
  return (
    <Tooltip side="right" content={<span className="flex items-center gap-xs whitespace-nowrap">{!labels && <span>{label}</span>}{!labels && extra && <span>·</span>}{extra}</span>}>
      {children}
    </Tooltip>
  );
}

export function RailItemBody({ icon: Icon, label, badge }: {
  icon: LucideIcon;
  label: string;
  badge?: React.ReactNode;
}) {
  const labels = useNavLabels();
  return (
    <>
      <span className="relative flex h-6 w-6 shrink-0 items-center justify-center">
        <Icon size={ICON.control} strokeWidth={1.5} />
        {badge}
      </span>
      <span className={labels ? 'text-body leading-tight' : 'sr-only'}>{label}</span>
    </>
  );
}
