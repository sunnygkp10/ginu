/** A quiet transcript line. An edit line also carries the file and line it is
 *  about (`path`/`line`, from the engine, never read out of the text); when an
 *  editor is chosen in Settings › Appearance and this is not a phone, the text
 *  links to `<scheme>://file/<path>:<line>`. A phone has no editor to open. */

import { useIsDesktop } from '../../app/useBreakpoint';
import { editorUri } from '../../app/editorLinks';
import { useView } from '../../store/view';

export function SystemLine({ text, path, line, className, style }: {
  text: string;
  path?: string;
  line?: number;
  className?: string;
  style?: React.CSSProperties;
}) {
  const editor = useView((s) => s.editor);
  const isDesktop = useIsDesktop();
  const href = isDesktop ? editorUri(editor, path, line) : null;
  return (
    <div className={className} style={style}>
      {href
        ? <a href={href} className="text-accent-text underline decoration-dotted underline-offset-2 transition hover:decoration-solid">{text}</a>
        : text}
    </div>
  );
}
