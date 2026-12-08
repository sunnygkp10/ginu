import { Search } from 'lucide-react';
import { Tooltip } from '../components/Tooltip';
import { useActionLabel } from '../keys/useActionLabel';
import { useSearchUi } from './searchUi';
import { ICON } from '../components/icons'
import { IconButton } from '../components/IconButton';

/**
 * The top-bar entry to global search — where people look for it. Icon only,
 * the colour of its neighbours in the bar, a finger-sized hit area on a phone.
 * The tooltip names the key as it is bound now.
 */
export function SearchButton() {
  const key = useActionLabel('search.global');
  const open = useSearchUi((s) => s.open);
  return (
    <Tooltip content={key ? `search everything (${key})` : 'search everything'}>
      <IconButton
        variant="ghost" size="compact" tooltip={false}
        label="search everything"
        aria-expanded={open}
        onClick={() => useSearchUi.getState().toggleSearch()}
        className="shrink-0"
      >
        <Search size={ICON.control} strokeWidth={1.5} />
      </IconButton>
    </Tooltip>
  );
}
