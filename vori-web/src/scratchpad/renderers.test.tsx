/**
 * The `Choice` component's two modes (packsui, task 32): read-only for the
 * live conversation's scratchpad (a question answered by voice or typing,
 * never a click) versus interactive when a caller passes `onSelect` — the
 * install flow's dedup ask reuses this exact component rather than a
 * second question UI, so its click behaviour needs its own coverage.
 */
import { act, fireEvent, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, test, vi } from 'vitest';
import { useConversation, useSession } from '../store/slices';
const sent = vi.hoisted(() => vi.fn());
vi.mock('../connection/connection', () => ({
  connection: {
    act: (act: string, params: unknown, done?: (ok: boolean, why?: string) => void) => {
      sent(act, params);
      done?.(true);
      return 'rid-1';
    },
    query: () => new Promise(() => {}),
  },
}));
import { renderWithProviders as render } from '../testUtils';
import { Choice, ComponentRenderer, parseComponent } from './renderers';
import type { ChoiceComponent, CodeComponent, LinkComponent } from 'vori-types';

const OBJ: ChoiceComponent = {
  type: 'choice',
  question: 'checker (agent) already exists — what do you want to do?',
  options: [
    { id: 'replace', key: 'replace', label: 'overwrite your copy' },
    { id: 'keep', key: 'keep mine', label: 'leave it exactly as it is' },
  ],
};

describe('Choice: read-only (scratchpad conversation)', () => {
  test('renders the voice/type hint and fires nothing on click', () => {
    render(<Choice obj={OBJ} />);
    expect(screen.getByText('answer by voice, or type it')).toBeInTheDocument();
    expect(screen.queryAllByRole('button')).toHaveLength(0);
  });
});

describe('Choice: interactive (packsui install flow)', () => {
  test('renders a button per option and never the voice hint', () => {
    render(<Choice obj={OBJ} onSelect={() => {}} />);
    expect(screen.queryByText('answer by voice, or type it')).not.toBeInTheDocument();
    expect(screen.getAllByRole('button')).toHaveLength(2);
  });

  test('clicking an option calls onSelect with its id', () => {
    const onSelect = vi.fn();
    render(<Choice obj={OBJ} onSelect={onSelect} />);
    fireEvent.click(screen.getByText('overwrite your copy'));
    expect(onSelect).toHaveBeenCalledWith('replace');
  });

  test('an option with no id falls back to its key', () => {
    const onSelect = vi.fn();
    const noId: ChoiceComponent = {
      type: 'choice',
      options: [{ label: 'and do the same for the rest', key: '□' }],
    };
    render(<Choice obj={noId} onSelect={onSelect} />);
    fireEvent.click(screen.getByText('and do the same for the rest'));
    expect(onSelect).toHaveBeenCalledWith('□');
  });
});

describe('code component', () => {
  test('a code component with only "text" renders its content', () => {
    const obj: CodeComponent = { type: 'code', title: 'example.py', language: 'python', text: 'print("hi")' };
    const { container } = render(<ComponentRenderer obj={obj} />);
    // the syntax pass splits the body across several spans, so this checks
    // the flattened text rather than a single exact-match node
    expect(container.querySelector('pre')?.textContent).toBe('print("hi")');
  });

  describe('the block copy button', () => {
    beforeEach(() => {
      Object.defineProperty(navigator, 'clipboard', {
        value: { writeText: vi.fn().mockResolvedValue(undefined) },
        configurable: true,
      });
    });

    test('a fails-if-missing check: the block carries its own copy button', () => {
      const obj: CodeComponent = { type: 'code', title: 'example.py', language: 'python', text: 'print("hi")' };
      render(<ComponentRenderer obj={obj} />);
      expect(screen.getByRole('button', { name: 'copy code' })).toBeInTheDocument();
    });

    test('copies exactly the block\'s own text, not the title or any wrapper', async () => {
      const obj: CodeComponent = { type: 'code', title: 'example.py', language: 'python', text: 'print("hi")' };
      render(<ComponentRenderer obj={obj} />);
      fireEvent.click(screen.getByRole('button', { name: 'copy code' }));
      await act(async () => {});
      expect(navigator.clipboard.writeText).toHaveBeenCalledWith('print("hi")');
    });
  });
});

describe('link component', () => {
  const OBJ: LinkComponent = { type: 'link', title: 'release notes', url: 'https://vori.example/releases/0.4.1' };

  test('renders the url as a real external link', () => {
    render(<ComponentRenderer obj={OBJ} />);
    const link = screen.getByRole('link', { name: OBJ.url });
    expect(link).toHaveAttribute('href', OBJ.url);
    expect(link).toHaveAttribute('target', '_blank');
    expect(link).toHaveAttribute('rel', 'noreferrer');
  });

  test('an optional title still renders, from the shared component wrapper', () => {
    render(<ComponentRenderer obj={OBJ} />);
    expect(screen.getByText('release notes')).toBeInTheDocument();
  });

  test('a javascript: url is never rendered as a clickable link', () => {
    const dangerous: LinkComponent = { type: 'link', url: 'javascript:alert(1)' };
    render(<ComponentRenderer obj={dangerous} />);
    expect(screen.queryAllByRole('link')).toHaveLength(0);
    expect(screen.getByText('javascript:alert(1)')).toBeInTheDocument();
  });

  describe('the copy button', () => {
    beforeEach(() => {
      Object.defineProperty(navigator, 'clipboard', {
        value: { writeText: vi.fn().mockResolvedValue(undefined) },
        configurable: true,
      });
    });

    test('copies the url and shows a brief confirmation', async () => {
      render(<ComponentRenderer obj={OBJ} />);
      fireEvent.click(screen.getByRole('button', { name: /copy link/i }));
      await act(async () => {});
      expect(navigator.clipboard.writeText).toHaveBeenCalledWith(OBJ.url);
      expect(await screen.findByRole('button', { name: /^copied$/i })).toBeInTheDocument();
    });
  });
});

describe('parseComponent — the closed vocabulary', () => {
  test('recognises the new link type', () => {
    const obj = parseComponent(JSON.stringify({ type: 'link', url: 'https://vori.example' }));
    expect(obj?.type).toBe('link');
  });

  test('an invented type still refuses — it is not a component, just text', () => {
    expect(parseComponent(JSON.stringify({ type: 'widget', url: 'https://vori.example' }))).toBeNull();
  });
});

describe('qr and link: only http(s) is ever an href', () => {
  const HOSTILE = [
    'javascript:alert(1)',
    ' JavaScript:alert(1)',
    'JAVASCRIPT:alert(1)',
    '\tjavascript:alert(1)',
    'data:text/html,<script>alert(1)</script>',
    'vbscript:msgbox(1)',
    ' https://padded.example',
    '//schemeless.example',
  ];

  for (const kind of ['qr', 'link'] as const) {
    for (const url of HOSTILE) {
      test(`${kind} ${JSON.stringify(url)} renders inert text, no href`, () => {
        const { container } = render(<ComponentRenderer obj={{ type: kind, url }} />);
        expect(screen.queryAllByRole('link')).toHaveLength(0);
        expect(container.querySelector('[href]')).toBeNull();
        expect(container.querySelector('canvas')).toBeNull();
        expect(container.textContent).toContain(url.trim());
      });
    }

    test(`${kind} with a normal https url is still a real link`, () => {
      const url = 'https://vori.example/pair?t=1';
      render(<ComponentRenderer obj={{ type: kind, url }} />);
      expect(screen.getByRole('link', { name: url })).toHaveAttribute('href', url);
    });
  }

  test('mixed-case HTTPS is accepted', () => {
    render(<ComponentRenderer obj={{ type: 'qr', url: 'HTTPS://vori.example' }} />);
    expect(screen.getByRole('link')).toHaveAttribute('href', 'HTTPS://vori.example');
  });
});

describe('table: wide content scrolls instead of clipping', () => {
  const wide = {
    type: 'table',
    columns: ['Name', 'Notes'],
    rows: [['alpha', 'a very long cell '.repeat(30)], ['beta', 'https://example.com/' + 'x'.repeat(200)]],
  };

  test('sits in its own horizontal scroller, header and body in one table', () => {
    render(<ComponentRenderer obj={wide as never} />);
    const scroller = screen.getByTestId('table-scroll');
    expect(scroller.className).toContain('overflow-x-auto');
    expect(scroller.className).toContain('min-w-0');
    const table = scroller.querySelector('table')!;
    expect(table.className).toContain('w-max');
    expect(table.querySelector('thead')).not.toBeNull();
    expect(table.querySelector('tbody')).not.toBeNull();
  });

  test('header is body semibold, sentence case, like a markdown table — not faint tracked caps', () => {
    render(<ComponentRenderer obj={wide as never} />);
    const th = screen.getByTestId('table-scroll').querySelector('th')!;
    expect(th.className).toContain('text-body');
    expect(th.className).toContain('font-semibold');
    expect(th.className).not.toContain('uppercase');
    expect(th.className).not.toContain('fg-faint');
  });

  test('cells wrap and are width-capped rather than forcing absurd widths', () => {
    render(<ComponentRenderer obj={wide as never} />);
    const cell = screen.getByTestId('table-scroll').querySelector('td')!;
    expect(cell.className).toContain('max-w-[40ch]');
    expect(cell.className).toContain('break-words');
  });
});

describe('list component: object items', () => {
  const list = (items: unknown[]) => ({ type: 'list', items }) as unknown as Parameters<typeof ComponentRenderer>[0]['obj'];

  test('plain strings keep working', () => {
    render(<ComponentRenderer obj={list(['one', 'two'])} />);
    expect(screen.getByText('one')).toBeInTheDocument();
    expect(screen.getAllByRole('listitem')).toHaveLength(2);
  });

  test('{title, caption} renders the title and the caption, never [object Object]', () => {
    const { container } = render(<ComponentRenderer obj={list([{ title: 'Fixtures', caption: 'the shared ones' }])} />);
    expect(screen.getByText('Fixtures')).toBeInTheDocument();
    expect(screen.getByText('the shared ones')).toBeInTheDocument();
    expect(container.textContent).not.toContain('[object Object]');
  });

  test('{title} alone has no caption element', () => {
    render(<ComponentRenderer obj={list([{ title: 'Only a title' }])} />);
    expect(screen.getByText('Only a title')).toBeInTheDocument();
  });

  test('an unrecognised shape falls back to JSON text', () => {
    const { container } = render(<ComponentRenderer obj={list([{ foo: 1 }, 7, null])} />);
    expect(container.textContent).toContain('{"foo":1}');
    expect(container.textContent).toContain('7');
    expect(container.textContent).not.toContain('[object Object]');
  });
});

describe('Choice: option detail', () => {
  test('renders a detail under the label, read-only too', () => {
    const obj: ChoiceComponent = {
      type: 'choice',
      options: [{ key: 'A', label: 'Small', detail: 'Fast, but only covers one screen.' }],
    };
    render(<Choice obj={obj} />);
    expect(screen.getByText('Fast, but only covers one screen.')).toBeInTheDocument();
    expect(screen.queryAllByRole('button')).toHaveLength(0);
  });
});

describe('Choice: live conversation (click submits the typed answer)', () => {
  const LIVE: ChoiceComponent = {
    type: 'choice',
    question: 'Which one?',
    options: [
      { key: 'A', label: 'first', detail: 'the first thing' },
      { key: 'B', label: 'second' },
    ],
  };
  beforeEach(() => {
    sent.mockClear();
    useConversation.getState().apply({ ...useConversation.getState().data, lines: [] }, 1);
  });

  test('a click sends `B — second` through the say act and marks the choice', async () => {
    render(<Choice obj={LIVE} live />);
    expect(screen.queryByText('answer by voice, or type it')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /second/ }));
    expect(sent).toHaveBeenCalledWith('say', { text: 'B — second' });
    await waitFor(() => expect(screen.getByRole('button', { name: /second/ })).toHaveAttribute('aria-pressed', 'true'));
    expect(screen.getByRole('button', { name: /first/ })).toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: /first/ }));
    expect(sent).toHaveBeenCalledTimes(1);
  });

  test('an answer that arrives first (voice or typing) closes the card', async () => {
    render(<Choice obj={LIVE} live />);
    act(() => {
      useConversation.getState().apply(
        { ...useConversation.getState().data, lines: [{ kind: 'you', text: 'the first one' }] }, 2);
    });
    await waitFor(() => expect(screen.getByRole('button', { name: /first/ })).toBeDisabled());
    fireEvent.click(screen.getByRole('button', { name: /second/ }));
    expect(sent).not.toHaveBeenCalled();
  });

  test('a card without `live` stays read-only', () => {
    render(<Choice obj={LIVE} />);
    expect(screen.queryAllByRole('button')).toHaveLength(0);
  });
});

describe('a stored page: recorded-explainer controls', () => {
  const PAGE = { type: 'page', page: 'pg-0123abcd', version: 1, text: 'plain' } as unknown as Parameters<typeof ComponentRenderer>[0]['obj'];
  const slot = (id: string) => act(() => {
    useSession.setState({ data: { player: {
      id, version: 1, state: 'paused', reason: '', i: 0, t0: 0, t: 12, duration: 120, chapter: '', seq: 1,
    } } as never });
  });

  test('play/pause and the seek bar are mounted when the player holds this page', async () => {
    slot('pg-0123abcd');
    render(<ComponentRenderer obj={PAGE} />);
    expect(await screen.findByTestId('toggle')).toBeInTheDocument();
    expect(screen.getByTestId('seek-track')).toBeInTheDocument();
  });

  test('a page whose recording is not the one loaded has no controls', async () => {
    slot('pg-other');
    render(<ComponentRenderer obj={PAGE} />);
    await waitFor(() => expect(document.querySelector('[data-player="empty"]')).not.toBeNull());
    expect(screen.queryByTestId('toggle')).toBeNull();
  });
});
