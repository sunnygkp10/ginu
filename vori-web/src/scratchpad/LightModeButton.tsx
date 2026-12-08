import { Sun } from 'lucide-react';
import { IconButton } from '../components/IconButton';
import { ICON } from '../components/icons';
import { useContext } from 'react';
import { useView } from '../store/view';
import { InPadContext, usePadScope } from './padEngage';

/** Flips the pad's OWN content to the opposite base, leaving every other
 *  surface in whatever theme is active. Themes already scope below :root, so
 *  PadScope just sets the attribute locally. The button only writes the
 *  preference (view.ts `padLight`); nothing reads its `light` back to style
 *  anything but itself. Shared by the pad header, its full-screen views and
 *  the full-screen diagram viewer. */
export function LightModeButton({ light, onToggle }: { light: boolean; onToggle: () => void }) {
  const appLight = useView((s) => s.resolvedTheme.startsWith('light-'));
  return (
    <IconButton
      size="compact"
      variant="ghost"
      tooltip={false}
      label={light ? 'read in the app theme' : appLight ? 'read in a dark theme' : 'read in a light theme'}
      aria-pressed={light}
      onClick={onToggle}
    >
      <Sun size={ICON.inline} strokeWidth={1.5} />
    </IconButton>
  );
}

/** The sun button wired to the pad's preference, for a view that has no
 *  `light` of its own (the full-screen diagram viewer). Renders only inside
 *  a pad: a diagram in the transcript has no pad to flip. */
export function PadLightToggle() {
  const inPad = useContext(InPadContext);
  const light = usePadScope() !== undefined;
  if (!inPad) return null;
  return <LightModeButton light={light} onToggle={() => useView.getState().set({ padLight: !useView.getState().padLight })} />;
}
