/**
 * The remote client's force-refresh: one small icon in the top bar, no menu,
 * no machine name. A desktop app is local and always current, so it shows
 * nothing there; only a client that reached the Mac remotely (the phone's
 * browser, `isRemoteClient()`) can be behind, and this asks for full state.
 * `connection.resync()` is the same call the machine menu's "resync" made —
 * it is deliberately not a page reload.
 */

import { RefreshCw } from 'lucide-react';
import { connection } from '../connection/connection';
import { isRemoteClient } from '../remote/connect';
import { ICON } from './icons';
import { IconButton } from './IconButton';
import { Tooltip } from './Tooltip';

export function ResyncButton() {
  if (!isRemoteClient()) return null;
  return (
    <Tooltip content="resync">
      <IconButton variant="ghost" size="compact" tooltip={false} label="resync"
                  onClick={() => connection.resync()} className="shrink-0">
        <RefreshCw size={ICON.control} strokeWidth={1.5} />
      </IconButton>
    </Tooltip>
  );
}
