/**
 * Contains a render crash to the surface that threw it, instead of the
 * whole page going white (the Engine settings incident: one missing
 * field, `cap.current > cap.default` on `undefined`, killed the app).
 * The frontend and the Python session version independently, so a
 * running session commonly serves an older schema than the bundle
 * expects — new fields will be `undefined` on a stale server. Guard at
 * the read site where that's cheap (nullish fallback, `useWired`
 * disabling controls — see Engine.tsx's `WorkerCap`); this is the net
 * for what a guard misses.
 *
 * `compact` is for a screen that is a list of independent parts (a
 * settings section, a panel row): the one broken part shows its fallback
 * inline, the others keep working. The default (non-compact) size is
 * for a route boundary — a whole screen gone, chrome around it alive.
 * Getting OUT of the fallback is `resetKey` and the Retry button. Until
 * the resync work there was no reset path at all — `getDerivedStateFromError`
 * set `error` and nothing ever cleared it — so a boundary instance that
 * caught once rendered its fallback forever, and because both route
 * elements are this same component type at the same tree position, React
 * preserves the instance across a section change and navigating away and
 * back did not clear it either. A crashed screen lasted until a page
 * reload, which the desktop shell has no affordance for
 * (cause 5).
 */

import { Component, type ErrorInfo, type ReactNode } from 'react';
import { TriangleAlert } from 'lucide-react';
import { Button } from './Button';
import { ICON } from './icons'

interface Props {
  surface: string;
  compact?: boolean;
  /** Any change clears the error and re-renders the children. App.tsx
   *  passes the resync counter, so asking for a resync also un-sticks
   *  every crashed section — the state that broke it is on its way. */
  resetKey?: string | number;
  children: ReactNode;
}

interface State {
  error: Error | null;
}

export class ErrorBoundary extends Component<Props, State> {
  state: State = { error: null };

  static getDerivedStateFromError(error: Error): State {
    return { error };
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error(`[ErrorBoundary] "${this.props.surface}" crashed:`, error, info.componentStack);
  }

  componentDidUpdate(prev: Props) {
    if (this.state.error && prev.resetKey !== this.props.resetKey) {
      this.setState({ error: null });
    }
  }

  private retry = () => this.setState({ error: null });

  render() {
    const { error } = this.state;
    if (!error) return this.props.children;
    const detail = error.message || String(error);

    if (this.props.compact) {
      return (
        <div className="flex items-start gap-sm rounded-sm border border-line px-md py-sm">
          <TriangleAlert size={ICON.inline} strokeWidth={1.5} className="mt-3xs shrink-0" style={{ color: 'var(--error)' }} />
          <span className="text-body text-fg-muted">
            <span className="text-fg">{this.props.surface}</span> crashed and could not render —{' '}
            <span className="font-mono text-label text-fg-faint">{detail}</span>{' '}
            <button type="button" onClick={this.retry} className="text-body text-fg-muted underline transition hover:text-fg">
              Retry
            </button>
          </span>
        </div>
      );
    }

    return (
      <div className="flex min-h-24 flex-1 items-center justify-center rounded-md border border-line p-2xl">
        <div className="flex max-w-md flex-col items-center gap-sm text-center">
          <TriangleAlert size={ICON.control} strokeWidth={1.5} style={{ color: 'var(--error)' }} />
          <span className="text-body text-fg-muted">
            <span className="text-fg">{this.props.surface}</span> hit an error and could not render
          </span>
          <span className="font-mono text-label text-fg-faint">{detail}</span>
          <Button variant="secondary" onClick={this.retry} className="vori-tap-min mt-2xs">Retry</Button>
        </div>
      </div>
    );
  }
}
