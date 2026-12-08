import { useEffect, useState } from 'react';

/** `Date.now()` re-read every `everyMs` while `active`; frozen otherwise, so
 *  a finished run's page never ticks. Lets an in-flight row show a timer. */
export function useNow(active: boolean, everyMs = 1000): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!active) return;
    setNow(Date.now());
    const id = setInterval(() => setNow(Date.now()), everyMs);
    return () => clearInterval(id);
  }, [active, everyMs]);
  return now;
}
