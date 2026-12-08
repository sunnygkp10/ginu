/**
 * The remote gate (`/gate`) — the only route reachable before
 * authentication in topology C. The screen itself is still unspecified
 * (architecture §11) and the pairing backend is pass-two work; the route
 * exists so path routing is complete, and states that honestly.
 */

import { NotWired } from '../../components/NotWired';
import { Wordmark } from '../../components/Wordmark';

export function GateScreen() {
  return (
    <div className="flex h-full flex-col items-center justify-center gap-2xl overflow-y-auto p-2xl">
      <div className="font-mono text-display text-fg">▌ ◉‿◉ ▐</div>
      <Wordmark className="text-fg-muted" />
      <div className="w-full max-w-sm">
        <NotWired what="remote gate (pairing token → session credential)" />
      </div>
    </div>
  );
}
