/**
 * The three `image` layouts and the two ways their pixels arrive.
 */
import { act, fireEvent, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, test, vi } from 'vitest';
import { renderWithProviders as render } from '../testUtils';
import { ComponentRenderer, parseComponent } from './renderers';
import type { ImageComponent } from 'vori-types';

const remote = vi.hoisted(() => ({ is: false }));
const query = vi.hoisted(() => vi.fn());
vi.mock('../remote/connect', async (orig) => ({
  ...(await orig<typeof import('../remote/connect')>()),
  isRemoteClient: () => remote.is,
}));
vi.mock('../connection/connection', async (orig) => {
  const m = await orig<typeof import('../connection/connection')>();
  return { ...m, connection: { ...m.connection, query } };
});

const A = 'a'.repeat(32);
const B = 'b'.repeat(32);
const C = 'c'.repeat(32);

const single: ImageComponent = {
  type: 'image', layout: 'single',
  images: [{ id: A, w: 1200, h: 800, caption: 'the login page' }],
};
const grid: ImageComponent = {
  type: 'image', layout: 'grid',
  images: [
    { id: A, w: 400, h: 300, caption: 'one' },
    { id: B, w: 300, h: 400, caption: 'two' },
    { id: C, w: 800, h: 800, caption: 'three' },
  ],
};
const compare: ImageComponent = {
  type: 'image', layout: 'compare',
  images: [
    { id: A, w: 1000, h: 500, label: 'before' },
    { id: B, w: 400, h: 900, label: 'after' },
  ],
};

beforeEach(() => {
  remote.is = false;
  query.mockReset();
});

describe('image: single', () => {
  test('one picture from the local route, with its caption', () => {
    render(<ComponentRenderer obj={single} />);
    const img = screen.getByRole('img', { name: 'the login page' });
    expect(img).toHaveAttribute('src', `/scratch-img/${A}`);
    expect(screen.getByText('the login page', { selector: 'figcaption' })).toBeInTheDocument();
  });

  test('click opens the zoom view; the close button leaves it', () => {
    render(<ComponentRenderer obj={single} />);
    fireEvent.click(screen.getByRole('button', { name: 'open full screen to zoom' }));
    expect(screen.getByTestId('zoom-viewport')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'close image' }));
    expect(screen.queryByTestId('zoom-viewport')).not.toBeInTheDocument();
  });
});

describe('image: inside the Tauri shell', () => {
  test('asks the query channel — a relative /scratch-img URL would hit tauri://localhost', async () => {
    vi.stubGlobal('location', { ...window.location, protocol: 'tauri:', hostname: 'localhost' });
    try {
      // its own id: imageSource keeps a module-level cache the other tests warm
      const T = 'e'.repeat(32);
      query.mockResolvedValue({ mime: 'image/png', data: 'AAAA' });
      render(<ComponentRenderer obj={{ ...single, images: [{ ...single.images[0], id: T }] }} />);
      const img = await screen.findByRole('img', { name: 'the login page' });
      expect(img).toHaveAttribute('src', 'data:image/png;base64,AAAA');
      expect(query).toHaveBeenCalledWith('scratch.image', { id: T, variant: 'fit' });
    } finally {
      vi.unstubAllGlobals();
    }
  });
});

describe('image: grid', () => {
  test('every tile has its caption under it', () => {
    render(<ComponentRenderer obj={grid} />);
    for (const c of ['one', 'two', 'three']) {
      expect(screen.getByText(c, { selector: 'figcaption' })).toBeInTheDocument();
    }
    expect(screen.getAllByRole('img')).toHaveLength(3);
  });

  test('a tile opens full screen and there is a way back', () => {
    render(<ComponentRenderer obj={grid} />);
    fireEvent.click(screen.getByRole('button', { name: 'open two full screen' }));
    const back = screen.getByRole('button', { name: 'close image' });
    expect(screen.getAllByRole('img', { name: 'two' })).toHaveLength(2);
    fireEvent.click(back);
    expect(screen.queryByRole('button', { name: 'close image' })).not.toBeInTheDocument();
    expect(screen.getAllByRole('img', { name: 'two' })).toHaveLength(1);
  });

  test('two columns on the phone, three at desktop width', () => {
    const { container } = render(<ComponentRenderer obj={grid} />);
    const cls = container.querySelector('.grid')!.className;
    expect(cls).toContain('grid-cols-2');
    expect(cls).toContain('md:grid-cols-3');
  });
});

describe('image: compare', () => {
  test('desktop: side by side with labels, no slider', () => {
    render(<ComponentRenderer obj={compare} />);
    expect(screen.getByText('before', { selector: 'figcaption' })).toBeInTheDocument();
    expect(screen.getByText('after', { selector: 'figcaption' })).toBeInTheDocument();
    expect(screen.queryByRole('slider')).not.toBeInTheDocument();
  });

  test('different sizes share one frame shape', () => {
    const { container } = render(<ComponentRenderer obj={compare} />);
    const frames = Array.from(container.querySelectorAll('figure > button')) as HTMLElement[];
    expect(frames).toHaveLength(2);
    expect(frames[0].style.aspectRatio).toBe(frames[1].style.aspectRatio);
    expect(frames[0].style.aspectRatio).not.toBe('');
  });

  test('narrow: one frame, a drag slider, both labels', () => {
    render(<ComponentRenderer obj={compare} narrow />);
    expect(screen.getAllByRole('img')).toHaveLength(2);
    const slider = screen.getByRole('slider');
    expect(slider).toHaveAttribute('aria-valuenow', '50');
    expect(screen.getByText('before')).toBeInTheDocument();
    expect(screen.getByText('after')).toBeInTheDocument();
    fireEvent.keyDown(slider, { key: 'ArrowRight' });
    expect(slider).toHaveAttribute('aria-valuenow', '55');
    fireEvent.keyDown(slider, { key: 'Home' });
    expect(slider).toHaveAttribute('aria-valuenow', '0');
  });

  test('narrow: dragging across the frame moves the divider', () => {
    render(<ComponentRenderer obj={compare} narrow />);
    const frame = screen.getByTestId('compare-slider');
    frame.getBoundingClientRect = () => ({ left: 0, width: 200, top: 0, height: 100, right: 200, bottom: 100, x: 0, y: 0, toJSON() {} });
    fireEvent.pointerDown(frame, { clientX: 50, pointerId: 1 });
    expect(screen.getByRole('slider')).toHaveAttribute('aria-valuenow', '25');
    fireEvent.pointerMove(frame, { clientX: 150, pointerId: 1 });
    expect(screen.getByRole('slider')).toHaveAttribute('aria-valuenow', '75');
    fireEvent.pointerUp(frame, { pointerId: 1 });
    fireEvent.pointerMove(frame, { clientX: 10, pointerId: 1 });
    expect(screen.getByRole('slider')).toHaveAttribute('aria-valuenow', '75');
  });
});

describe('image: where the pixels come from', () => {
  test('the phone asks the query channel for the fit copy, never the route', async () => {
    remote.is = true;
    query.mockResolvedValue({ mime: 'image/jpeg', data: 'AAAA' });
    render(<ComponentRenderer obj={single} />);
    await waitFor(() => expect(screen.getByRole('img', { name: 'the login page' }))
      .toHaveAttribute('src', 'data:image/jpeg;base64,AAAA'));
    expect(query).toHaveBeenCalledWith('scratch.image', { id: A, variant: 'fit' });
  });

  test('a failed phone fetch says so instead of a broken picture', async () => {
    remote.is = true;
    query.mockRejectedValue(new Error('nope'));
    render(<ComponentRenderer obj={{ ...single, images: [{ ...single.images[0], id: 'd'.repeat(32) }] }} />);
    await waitFor(() => expect(screen.getByText('image unavailable')).toBeInTheDocument());
    await act(async () => {});
  });

  test('a malformed id is never put in a URL; the pane shows the text form', () => {
    const bad = { type: 'image', layout: 'single', text: '/tmp/x.png — hi',
      images: [{ id: '../../etc/passwd', w: 1, h: 1 }] } as unknown as ImageComponent;
    render(<ComponentRenderer obj={bad} />);
    expect(screen.queryByRole('img')).not.toBeInTheDocument();
    expect(screen.getByText('/tmp/x.png — hi')).toBeInTheDocument();
  });
});

describe('image: the vocabulary', () => {
  test('parseComponent accepts the type', () => {
    expect(parseComponent(JSON.stringify(single))?.type).toBe('image');
  });
});
