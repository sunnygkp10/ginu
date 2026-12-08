/** The layout switch at the canvas's top right: one raised group, two icon
 *  buttons — vertical (steps stacked, top to bottom) and horizontal (steps in
 *  a row, left to right). The active one carries the accent edge and fill,
 *  the same mark the joined `Segmented` control uses. */
import { Columns3, Rows3 } from 'lucide-react';
import { IconButton } from '../../components/IconButton';
import { Sheet } from '../../components/Sheet';
import { ICON } from '../../components/icons';
import type { Direction } from './layout';

export function OrientationControl({ value, onChange }: {
  value: Direction; onChange: (d: Direction) => void;
}) {
  const one = (d: Direction, label: string, icon: React.ReactNode) => {
    const on = value === d;
    return (
      <IconButton
        size="compact" label={label} variant="ghost"
        aria-pressed={on} onClick={() => onChange(d)}
        style={on ? { background: 'var(--accent-bg)', color: 'var(--accent-text)', boxShadow: 'inset 0 -2px var(--accent)' } : undefined}
      >
        {icon}
      </IconButton>
    );
  };
  return (
    <Sheet level="raised" as="div" role="group" aria-label="graph layout" className="flex items-center gap-3xs p-3xs">
      {one('TB', 'Vertical layout — top to bottom', <Rows3 size={ICON.inline} strokeWidth={1.5} />)}
      {one('LR', 'Horizontal layout — left to right', <Columns3 size={ICON.inline} strokeWidth={1.5} />)}
    </Sheet>
  );
}
