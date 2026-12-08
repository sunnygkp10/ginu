import type { AgentStatus } from 'vori-types';
import type { StatusMsg, TabState } from '../app/host';

export function tabState(status: AgentStatus): TabState {
  switch (status) {
    case 'running': case 'queued': case 'spawned': return 'busy';
    case 'blocked': return 'needs-you';
    case 'parked': return 'parked';
    case 'failed': return 'error';
    default: return 'idle';
  }
}

export function overallState(tabs: Array<{ state: TabState }>): StatusMsg['state'] {
  if (tabs.some((t) => t.state === 'needs-you')) return 'needs-you';
  if (tabs.some((t) => t.state === 'busy')) return 'busy';
  return 'idle';
}
