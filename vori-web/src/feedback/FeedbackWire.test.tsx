/**
 * The feedback form against the REAL `Connection`, down to the frame that goes
 * on the wire. `FeedbackModule.test.tsx` mocks `connection.act` and so never
 * saw the bug: the form's `type` param was spread over the act
 * frame's own `type`, and the server dropped the frame without a word.
 *
 * The far end of this test is the socket frame; the Python side
 * (`scripts/test_feedback_wire.py`) picks the same frame up and asserts the
 * outbound POST to /api/feedback. Nothing here touches the network.
 */
import { fireEvent, screen } from '@testing-library/react';
import { beforeEach, describe, expect, test, vi } from 'vitest';
import { renderWithProviders as render } from '../testUtils';
import { Connection, type Transport } from '../connection/connection';
import { useWiredStore } from '../store/wired';

const live = vi.hoisted(() => ({ conn: undefined as unknown }));
vi.mock('../app/useBreakpoint', () => ({ useIsDesktop: () => true }));
vi.mock('../connection/connection', async (orig) => {
  const real = await orig<typeof import('../connection/connection')>();
  return { ...real, get connection() { return live.conn; } };
});

import { FeedbackBugRailButton, FeedbackModule, useFeedbackShell } from './FeedbackModule';

class FakeTransport implements Transport {
  readyState: number = WebSocket.OPEN;
  sent: string[] = [];
  onopen: ((ev: Event) => void) | null = null;
  onmessage: ((ev: MessageEvent) => void) | null = null;
  onclose: ((ev: CloseEvent) => void) | null = null;
  onerror: ((ev: Event) => void) | null = null;
  send(data: string | ArrayBufferLike | Blob | ArrayBufferView): void {
    this.sent.push(typeof data === 'string' ? data : '<binary>');
  }
  close(): void { this.readyState = WebSocket.CLOSED; }
  frames(): Array<Record<string, unknown>> {
    return this.sent.map((s) => JSON.parse(s) as Record<string, unknown>);
  }
}

let transport: FakeTransport;

beforeEach(() => {
  transport = new FakeTransport();
  const c = new Connection('ws://never-opened.invalid/ws');
  c.bindTransport(transport);
  live.conn = c;
  useFeedbackShell.setState({ open: false });
  useWiredStore.setState({
    ready: true, acts: new Set(['feedback_excerpt', 'feedback_submit']), queries: undefined,
  });
});

describe('feedback submit on the wire', () => {
  test('a bug report leaves as an act frame the server can route', () => {
    render(<><FeedbackBugRailButton /><FeedbackModule /></>);
    fireEvent.click(screen.getByRole('button', { name: 'Report a bug' }));
    fireEvent.change(screen.getByLabelText('Title'), { target: { value: 'Mic dropped' } });
    fireEvent.change(screen.getByLabelText('Description'), { target: { value: 'It just stopped.' } });
    fireEvent.click(screen.getByRole('button', { name: 'Submit' }));
    const frame = transport.frames().find((f) => f.act === 'feedback_submit');
    expect(frame, 'no feedback_submit frame was sent').toBeDefined();
    // the envelope survives, and the report's kind rides under its own name
    expect(frame).toMatchObject({
      type: 'act', act: 'feedback_submit', kind: 'bug',
      title: 'Mic dropped', text: 'It just stopped.',
    });
  });
});

describe('act frame envelope', () => {
  test('a param can never overwrite the frame type', () => {
    (live.conn as Connection).act(
      'feedback_submit', { type: 'bug', title: 't', text: 'x' } as never,
    );
    const frame = transport.frames().find((f) => f.act === 'feedback_submit');
    expect(frame?.type).toBe('act');
  });
});
