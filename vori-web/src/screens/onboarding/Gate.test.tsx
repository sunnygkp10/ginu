/** Gate.tsx, the browser-tab door (no `__TAURI__` in jsdom, so this
 *  exercises the `onboarding_accept` / `onboarding_decline` act path —
 *  the desktop's `invoke` path is exercised by hand on the app itself). */
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { renderWithProviders as render } from '../../testUtils';
import legalManifest from './legal/legal.json';
import { Gate } from './Gate';

const mockAct = vi.fn();

vi.mock('../../connection/connection', () => ({
  connection: {
    act: (...args: unknown[]) => mockAct(...args),
    query: vi.fn(),
  },
}));

beforeEach(() => {
  mockAct.mockReset();
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe('Gate', () => {
  test('Accept starts disabled and enables once the checkbox is checked', () => {
    render(<Gate />);
    const accept = screen.getByRole('button', { name: /accept and continue/i });
    expect(accept).toBeDisabled();

    const checkbox = screen.getByRole('checkbox');
    expect(checkbox).not.toBeChecked();
    fireEvent.click(checkbox);
    expect(checkbox).toBeChecked();
    expect(accept).toBeEnabled();

    fireEvent.click(accept);
    expect(mockAct).toHaveBeenCalledWith('onboarding_accept', expect.objectContaining({
      reporting_enabled: true,
    }), expect.any(Function));
  });

  test('turning the switch off is what sends reporting_enabled: false', () => {
    render(<Gate />);
    fireEvent.click(screen.getByRole('switch', { name: /basic usage reporting/i }));
    fireEvent.click(screen.getByRole('checkbox'));
    fireEvent.click(screen.getByRole('button', { name: /accept and continue/i }));
    expect(mockAct).toHaveBeenCalledWith('onboarding_accept', expect.objectContaining({
      reporting_enabled: false,
    }), expect.any(Function));
  });

  test('the reporting switch defaults on, with the disclosure line beside it', () => {
    render(<Gate />);
    const switchEl = screen.getByRole('switch', { name: /basic usage reporting/i });
    expect(switchEl).toHaveAttribute('aria-checked', 'true');
    expect(screen.getByText(/On by default: anonymous counts only/)).toBeInTheDocument();
  });

  test('the reporting explanation is collapsed to start, and expands on click', () => {
    render(<Gate />);
    const summary = screen.getByText('What this sends');
    const details = summary.closest('details') as HTMLDetailsElement;
    expect(details.open).toBe(false);
    fireEvent.click(summary);
    expect(details.open).toBe(true);
  });

  test('Decline calls onboarding_decline, not onboarding_accept', () => {
    render(<Gate />);
    fireEvent.click(screen.getByRole('button', { name: /decline and quit/i }));
    expect(mockAct).toHaveBeenCalledWith('onboarding_decline', {}, expect.any(Function));
    expect(mockAct).not.toHaveBeenCalledWith('onboarding_accept', expect.anything(), expect.anything());
  });

  test('does not display the "version 1" badge next to either heading', () => {
    render(<Gate />);
    // The document's own prose is free to say "version 1" (the privacy
    // notice's Changes section does) — only the heading's own badge, whose
    // text was exactly "version 1" with nothing else in the node, is gone.
    expect(screen.queryAllByText((content) => content.trim() === 'version 1')).toHaveLength(0);
  });

  test('the privacy notice collapses its activity-by-activity detail behind a disclosure', () => {
    render(<Gate />);
    const summary = screen.getByText('Show the full activity-by-activity detail');
    const details = summary.closest('details') as HTMLDetailsElement;
    expect(details.open).toBe(false);
    fireEvent.click(summary);
    expect(details.open).toBe(true);
  });

  test('both the user agreement and the privacy notice render in one titled panel, terms first', () => {
    const { container } = render(<Gate />);
    const paper = container.querySelector('[data-theme="light-iris"]') as HTMLElement;
    const seq = Array.from(paper.querySelectorAll('h2, h3, hr')).map((e) => (e.tagName === 'HR' ? 'HR' : e.textContent));
    expect(seq).toEqual(['User agreement', 'HR', 'Privacy notice']);
    // the heading is outside the panel, as a screen heading
    const heading = container.querySelector('h2') as HTMLElement;
    expect(heading?.textContent).toBe('User agreement and privacy notice');
    // the legal text itself is untouched, and still inside the one panel
    expect(paper.textContent).toContain('the Ginu desktop app, its phone connection, the iPhone app you install through TestFlight, the relay and the website');
    expect(paper.textContent).toContain('Every version is kept.');
    // one accept action for both, not a step-by-step wizard
    expect(screen.getAllByRole('button', { name: /accept and continue/i })).toHaveLength(1);
    expect(screen.queryByRole('button', { name: /^next$/i })).not.toBeInTheDocument();
  });

  test('legal body copy is set small: label-size paragraphs, outside the larger reading ramp', () => {
    const { container } = render(<Gate />);
    const papers = Array.from(container.querySelectorAll('[data-theme="light-iris"]'));
    expect(papers).toHaveLength(1); // terms + privacy share one panel
    for (const paper of papers) {
      const paras = Array.from(paper.querySelectorAll('p'));
      expect(paras.length).toBeGreaterThan(0);
      for (const p of paras) {
        expect(p.className).toContain('text-label');
        expect(p.closest('.doc-prose')).toBeNull();
      }
    }
  });

  test('accepting records both the terms and the privacy acceptance in one act', () => {
    render(<Gate />);
    fireEvent.click(screen.getByRole('checkbox'));
    fireEvent.click(screen.getByRole('button', { name: /accept and continue/i }));
    expect(mockAct).toHaveBeenCalledWith('onboarding_accept', expect.objectContaining({
      terms_version: legalManifest.terms.version,
      terms_sha256: legalManifest.terms.sha256,
      privacy_version: legalManifest.privacy.version,
      privacy_sha256: legalManifest.privacy.sha256,
      disclosure_version: legalManifest.disclosure_version,
    }), expect.any(Function));
  });

  describe('inside the desktop shell', () => {
    const shellReturning = (state: Record<string, unknown>) => {
      (window as unknown as { __TAURI__: unknown }).__TAURI__ = {
        event: {},
        core: { invoke: vi.fn().mockResolvedValue(state) },
      };
    };
    afterEach(() => { delete (window as unknown as { __TAURI__?: unknown }).__TAURI__; });

    test('a recorded "off" survives a change of terms', async () => {
      shellReturning({ needs_reaccept: true, previous_version: '0', reporting_enabled: false, reporting_decided: true });
      render(<Gate />);
      const sw = screen.getByRole('switch', { name: /basic usage reporting/i });
      await waitFor(() => expect(sw).toHaveAttribute('aria-checked', 'false'));
    });

    test('a fresh install (never answered) keeps the default on', async () => {
      shellReturning({ needs_reaccept: false, previous_version: '', reporting_enabled: false, reporting_decided: false });
      render(<Gate />);
      const sw = screen.getByRole('switch', { name: /basic usage reporting/i });
      await waitFor(() => expect(screen.getByText(/Before Ginu starts/)).toBeInTheDocument());
      expect(sw).toHaveAttribute('aria-checked', 'true');
    });

    test('a shell that predates reporting_decided has its off trusted', async () => {
      shellReturning({ needs_reaccept: true, previous_version: '0', reporting_enabled: false });
      render(<Gate />);
      const sw = screen.getByRole('switch', { name: /basic usage reporting/i });
      await waitFor(() => expect(sw).toHaveAttribute('aria-checked', 'false'));
    });
  });
});
