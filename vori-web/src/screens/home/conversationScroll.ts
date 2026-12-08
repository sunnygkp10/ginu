import { create } from 'zustand';

/**
 * "Take me to the latest line", reachable from outside the conversation.
 * Conversation registers the same function its "jump to the latest" button
 * calls; the phone's voice strip calls it when tapped on Home. A store
 * rather than a prop because the two are siblings under App with no
 * natural parent, and nothing here is state — `toEnd` is null whenever no
 * conversation is mounted, and a tap then does nothing.
 */
interface ConversationScroll {
  toEnd: (() => void) | null;
  register: (fn: () => void) => void;
  /** only clears if `fn` is still the registered one — a second mounted
   *  conversation (the desktop bar's panel) must not be unhooked by the first */
  unregister: (fn: () => void) => void;
}

export const useConversationScroll = create<ConversationScroll>((set) => ({
  toEnd: null,
  register: (fn) => set({ toEnd: fn }),
  unregister: (fn) => set((s) => (s.toEnd === fn ? { toEnd: null } : s)),
}));
