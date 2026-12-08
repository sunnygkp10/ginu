import { afterEach, describe, expect, it, vi } from 'vitest';
import { render, fireEvent } from '@testing-library/react';
import { installExternalLinkFallback } from './externalLinks';
import MarkdownView from '../scratchpad/MarkdownView';

type W = { __TAURI__?: unknown };
const setShell = (invoke: ReturnType<typeof vi.fn>) => {
  (window as unknown as W).__TAURI__ = { event: { listen: vi.fn(), emit: vi.fn() }, core: { invoke } };
};
afterEach(() => { delete (window as unknown as W).__TAURI__; });

describe('external links', () => {
  it('in the shell, a markdown link click calls open_external_url and is prevented', () => {
    const invoke = vi.fn().mockResolvedValue(undefined);
    setShell(invoke);
    const { getByText } = render(<MarkdownView text="[go](https://example.com/x)" />);
    const notPrevented = fireEvent.click(getByText('go'));
    expect(invoke).toHaveBeenCalledWith('open_external_url', { url: 'https://example.com/x' });
    expect(notPrevented).toBe(false);
  });

  it('in a browser tab, the click is left alone', () => {
    const { getByText } = render(<MarkdownView text="[go](https://example.com/x)" />);
    const notPrevented = fireEvent.click(getByText('go'));
    expect(notPrevented).toBe(true);
  });

  it('shell: non-http links are never sent to the command', () => {
    const invoke = vi.fn().mockResolvedValue(undefined);
    setShell(invoke);
    const off = installExternalLinkFallback();
    document.body.innerHTML = '<a id="a" href="javascript:alert(1)" target="_blank">x</a><a id="b" href="file:///etc/hosts" target="_blank">y</a>';
    fireEvent.click(document.getElementById('a')!);
    fireEvent.click(document.getElementById('b')!);
    off();
    expect(invoke).not.toHaveBeenCalled();
  });

  it('document fallback routes any target=_blank anchor in the shell only', () => {
    const invoke = vi.fn().mockResolvedValue(undefined);
    document.body.innerHTML = '<a id="a" href="https://example.org/" target="_blank"><span id="s">x</span></a>';
    const off = installExternalLinkFallback();
    fireEvent.click(document.getElementById('s')!);
    expect(invoke).not.toHaveBeenCalled();
    setShell(invoke);
    fireEvent.click(document.getElementById('s')!);
    off();
    expect(invoke).toHaveBeenCalledWith('open_external_url', { url: 'https://example.org/' });
  });
});
