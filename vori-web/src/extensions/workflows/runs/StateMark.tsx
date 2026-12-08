/**
 * A run's or step's state as a dot and a word (plan §4: state is
 * `StatusDot` plus words). The dot's colour and the word's colour come
 * from the same tone, so they cannot disagree.
 */
import { StatusDot } from '../../../components/StatusDot';
import { stateColor, stateToken, stateWord } from '../runModel';

export function StateMark({ status, word }: { status: string; word?: string }) {
  return (
    <span className="inline-flex items-center gap-xs text-body font-medium"
          style={{ color: stateColor(status) }} data-state={status}>
      <StatusDot size="md" color={stateToken(status)} />
      {word ?? stateWord(status)}
    </span>
  );
}
