/** Work's reading container and prose measure; visual rules live in work.css. */
import type { ReactNode } from 'react';

export function Doc({ children }: { children: ReactNode }) {
  return <div className="work-document vori-content-enter">{children}</div>;
}

export function Prose({ children, className = '' }: { children: ReactNode; className?: string }) {
  return <div className={`work-prose ${className}`.trim()}>{children}</div>;
}
