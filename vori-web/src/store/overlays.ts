/**
 * Where the task-detail popup and the agent-log popup point — nothing
 * more. A caller that only knows a label or a run id (the attention bell
 * chief among them, attention/AttentionPanel.tsx) sets one of these and
 * the popup appears wherever the user already is, no route involved.
 *
 * Deliberately a leaf: this file imports nothing from screens/ or app/,
 * so screens can point the store without importing back the place that
 * mounts it (app/overlays.tsx owns that, once, globally) — the same
 * reason store/wired.ts and the other slice stores stay leaves.
 */

import { create } from 'zustand';

interface OverlayState {
  taskLabel: string | null;
  logRunId: string | null;
  openTask: (label: string) => void;
  openLog: (runId: string) => void;
  closeTask: () => void;
  closeLog: () => void;
}

export const useOverlay = create<OverlayState>((set) => ({
  taskLabel: null,
  logRunId: null,
  openTask: (label) => set({ taskLabel: label, logRunId: null }),
  openLog: (runId) => set({ taskLabel: null, logRunId: runId }),
  closeTask: () => set({ taskLabel: null }),
  closeLog: () => set({ logRunId: null }),
}));
