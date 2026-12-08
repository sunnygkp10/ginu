/**
 * The doors to /help (in-app help design §1). Desktop: the top bar's
 * question-mark menu (`HelpMenu`), shared with Feedback. Phone: this row
 * in the Settings index, the same grammar as the Feedback row beneath it,
 * because the phone's top bar has no room and the rail is not there.
 * Neither is gated on the backend: the guide is bundled and works offline.
 */

import { ChevronRight, CircleHelp } from 'lucide-react';
import { Link } from 'react-router-dom';
import { ICON } from '../components/icons'
import { ROW_RULE } from '../components/Divider';

export function HelpSettingsRow() {
  return (
    <Link
      to="/help"
      className={`flex w-full items-center gap-md py-md text-left ${ROW_RULE.below}`}
      style={{ minHeight: 44 }}
    >
      <CircleHelp size={ICON.control} strokeWidth={1.5} className="shrink-0 text-fg-muted" />
      <span className="flex min-w-0 flex-1 flex-col">
        <span className="text-body text-fg">Help</span>
        <span className="font-mono text-body text-fg-faint">The user guide, offline</span>
      </span>
      <ChevronRight size={ICON.control} strokeWidth={1.5} className="shrink-0 text-fg-faint" />
    </Link>
  );
}
