/**
 * Which way the workflow graph runs (plan §4.3, D12): top-to-bottom or
 * left-to-right. One setting for every workflow, remembered on this device
 * (localStorage, like the Backlog's sort) — a per-workflow setting would be
 * one more thing in the vault for no gain. A phone is always top-to-bottom:
 * the stored choice is kept, but not applied below the desktop breakpoint.
 */
import { useCallback, useState } from 'react';
import { useIsDesktop } from '../../app/useBreakpoint';
import type { Direction } from './layout';

const KEY = 'vori.workflow.orientation';

export function parseOrientation(v: string | null | undefined): Direction {
  return v === 'LR' ? 'LR' : 'TB';
}

export function loadOrientation(): Direction {
  try { return parseOrientation(localStorage.getItem(KEY)); } catch { return 'TB'; }
}

export function saveOrientation(d: Direction): void {
  try { localStorage.setItem(KEY, d); } catch { /* unavailable storage */ }
}

/** The direction to draw with, the stored choice, and whether the control
 *  should be offered at all. */
export function useOrientation(): {
  direction: Direction; choice: Direction; adjustable: boolean; set: (d: Direction) => void;
} {
  const desktop = useIsDesktop();
  const [choice, setChoice] = useState<Direction>(loadOrientation);
  const set = useCallback((d: Direction) => { setChoice(d); saveOrientation(d); }, []);
  return { direction: desktop ? choice : 'TB', choice, adjustable: desktop, set };
}
