/**
 * review-deferral-stuck.md §3: `CrossFade` (../app/motion.tsx) moves the
 * outgoing subtree into a leaving layer as a FRESH mount, so an unguarded
 * single-occupant slot gets reclaimed by the pane on its way out and then
 * wiped when the fade ends — taking whatever the incoming pane just wrote
 * with it. This drives the real `CrossFade` and the real `useHeaderSlot`
 * through exactly that swap and proves the header survives it, the same
 * collision `viewReport.ts`'s `useViewFacet` already guards against.
 */
import { act, render, screen, waitFor } from '@testing-library/react';
import { useCallback, useState } from 'react';
import type { ReactNode } from 'react';
import { describe, expect, test } from 'vitest';
import { CrossFade } from '../app/motion';
import { useHeaderSlot, type HeaderSlot } from './headerSlot';

/** The exact owner-keyed setter `HomeMarkSide` (HomeScreen.tsx) holds —
 *  only the current owner may clear the slot, mirroring `setFacet`
 *  (viewReport.ts). `useCallback` matters here for the same reason it does
 *  in HomeScreen.tsx: an unstable `headerSlot` identity is itself one of
 *  `useHeaderSlot`'s effect deps. */
function useOwnedHeaderSlot(): [ReactNode, HeaderSlot] {
  const [state, setState] = useState<{ owner: string; node: ReactNode } | null>(null);
  const set = useCallback<HeaderSlot>((owner, node) => {
    setState((cur) => {
      if (node === null) {
        if (!cur || cur.owner !== owner) return cur;
        return null;
      }
      return { owner, node };
    });
  }, []);
  return [state?.node ?? null, set];
}

function Pane({ label, headerSlot }: { label: string; headerSlot: HeaderSlot }) {
  useHeaderSlot(headerSlot, <span>header: {label}</span>, [label]);
  return <div>body: {label}</div>;
}

function Harness({ shownId }: { shownId: string }) {
  const [header, headerSlot] = useOwnedHeaderSlot();
  return (
    <div>
      <div data-testid="header">{header}</div>
      <CrossFade id={shownId}>
        <Pane label={shownId} headerSlot={headerSlot} />
      </CrossFade>
    </div>
  );
}

describe('the scratchpad header slot, across a CrossFade swap', () => {
  test('the incoming pane\'s header survives the outgoing pane\'s leaving-layer remount', async () => {
    const { rerender } = render(<Harness shownId="review" />);
    await waitFor(() => expect(screen.getByTestId('header').textContent).toBe('header: review'));

    // the swap: CrossFade keeps "review" mounted in a leaving layer (a
    // fresh mount — motion.tsx:123-132) while "component" mounts in the
    // main layer
    act(() => { rerender(<Harness shownId="component" />); });

    // immediately after the swap, the incoming pane's write must win —
    // not get clobbered by the leaving copy's remounted effect
    await waitFor(() => expect(screen.getByTestId('header').textContent).toBe('header: component'));

    // once the leaving layer's fade timer fires and it unmounts, the
    // header must still read the incoming pane's content — the exact bug
    // was the leaving copy's cleanup firing `headerSlot(null)` here
    await new Promise((r) => setTimeout(r, 80));
    expect(screen.getByTestId('header').textContent).toBe('header: component');
  });
});
