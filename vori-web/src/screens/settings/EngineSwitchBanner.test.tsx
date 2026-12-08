import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, test, vi } from 'vitest';
import type { SettingsSlice } from 'vori-types';
import { EngineSwitchBanner } from './EngineSwitchBanner';

type Engine = SettingsSlice['engine'];
const labelOf = (id: string) => ({ claude: 'Claude', codex: 'Codex' }[id] ?? id);
const engine = (over: Record<string, unknown> = {}) =>
  ({ platform: 'claude', platforms: ['claude', 'codex'], ...over }) as unknown as Engine;

describe('EngineSwitchBanner', () => {
  test('renders nothing when no switch is in flight', () => {
    render(<EngineSwitchBanner engine={engine()} requested={null} labelOf={labelOf} />);
    expect(screen.queryByTestId('engine-switch-banner')).toBeNull();
  });

  test('appears at the click, before the backend has said anything', () => {
    render(<EngineSwitchBanner engine={engine()} requested="codex" labelOf={labelOf} />);
    const banner = screen.getByTestId('engine-switch-banner');
    expect(banner).toHaveTextContent('Switching to Codex…');
    expect(banner.querySelector('.vori-spinner')).not.toBeNull();
  });

  test.each([
    ['preparing', /getting the handover ready/i],
    ['handover', /writing the handover/i],
    ['starting', /starting codex/i],
    ['waiting', /codex is ready.*next pause/i],
  ])('names the %s stage', (stage, text) => {
    render(<EngineSwitchBanner engine={engine({ switching: { from: 'claude', to: 'codex', stage } })}
      requested={null} labelOf={labelOf} />);
    expect(screen.getByTestId('engine-switch-banner')).toHaveTextContent(text);
  });

  test('an old backend without stage still shows progress, and an unknown stage does not crash', () => {
    const { rerender } = render(<EngineSwitchBanner
      engine={engine({ switching: { from: 'claude', to: 'codex' } })} requested={null} labelOf={labelOf} />);
    expect(screen.getByTestId('engine-switch-banner')).toHaveTextContent(/switching to codex.*next pause/i);
    rerender(<EngineSwitchBanner
      engine={engine({ switching: { from: 'claude', to: 'codex', stage: 'later' } })} requested={null} labelOf={labelOf} />);
    expect(screen.getByTestId('engine-switch-banner')).toHaveTextContent('Switching to Codex…');
  });

  test('a failed switch says so, names the engine it stayed on, and can be dismissed', () => {
    render(<EngineSwitchBanner
      engine={engine({ switch_failed: { to: 'codex', live: 'claude', reason: 'replacement would not come up' } })}
      requested={null} labelOf={labelOf} />);
    const alert = screen.getByRole('alert');
    expect(alert).toHaveTextContent(/couldn't switch to codex: replacement would not come up.*stays on claude/i);
    fireEvent.click(screen.getByRole('button', { name: 'Dismiss' }));
    expect(screen.queryByRole('alert')).toBeNull();
  });

  test('mounting and unmounting logs no React warning (Presence needs a DOM child)', () => {
    const err = vi.spyOn(console, 'error').mockImplementation(() => {});
    const { unmount } = render(<EngineSwitchBanner
      engine={engine({ switching: { from: 'claude', to: 'codex', stage: 'starting' } })} requested={null} labelOf={labelOf} />);
    unmount();
    expect(err).not.toHaveBeenCalled();
    err.mockRestore();
  });

  test('a new switch replaces an earlier failure', () => {
    render(<EngineSwitchBanner
      engine={engine({ switching: { from: 'claude', to: 'codex', stage: 'handover' },
        switch_failed: { to: 'codex', live: 'claude', reason: 'x' } })}
      requested={null} labelOf={labelOf} />);
    expect(screen.queryByRole('alert')).toBeNull();
    expect(screen.getByTestId('engine-switch-banner')).toBeInTheDocument();
  });
});
