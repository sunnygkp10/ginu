/**
 * A voice-opened remote shows its pairing QR and passcode in the Home
 * scratchpad: the `pairing` stream lands in the live store and the
 * scratchpad swaps to the card, whatever else Home was showing.
 */
import { act, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, test, vi } from 'vitest';
import { renderWithProviders as render } from '../../testUtils';
import { useLive } from '../../store/live';
import { useConversation, useSession } from '../../store/slices';
import { useWiredStore } from '../../store/wired';
import { HomeScreen } from './HomeScreen';

vi.mock('../../connection/connection', () => ({ connection: { act: vi.fn(), query: vi.fn() } }));

const BASE_SESSION = useSession.getState().data;
const BASE_CONVERSATION = useConversation.getState().data;

afterEach(() => {
  useLive.getState().setPairing({});
  useWiredStore.setState({
    ready: false, slices: new Set(), acts: null, streams: new Set(), queries: null, server: null,
  });
  useSession.getState().apply(BASE_SESSION, -1);
  useConversation.getState().apply(BASE_CONVERSATION, -1);
});

describe('HomeScreen — remote pairing card', () => {
  {
    test('the pairing stream puts the passcode in the scratchpad', () => {
      render(<MemoryRouter><HomeScreen /></MemoryRouter>);
      act(() => {
        useSession.getState().apply({ ...BASE_SESSION, landing: false }, 1);
        useConversation.getState().apply(BASE_CONVERSATION, 1);
        useWiredStore.getState().setFromHello({ conversation: 1, session: 1 });
      });
      act(() => {
        useLive.getState().setPairing({ url: 'https://relay.example/r/tok123', passcode: '482913' });
      });
      expect(screen.getByText(/passcode 482913/)).toBeInTheDocument();
    });
  }
});
