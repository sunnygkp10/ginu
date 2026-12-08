/**
 * The Agents builder's `create` gate (agentswrite, task 14), kept in its
 * own module with no UI imports so it's testable without pulling in the
 * screen's own import graph (Monaco, the area registry, the connection).
 *
 * A name and an ACCEPTED, non-empty use-when — never just a non-empty
 * one. A proposed or hand-typed use-when that hasn't been explicitly
 * accepted (the screen clears `useWhenAccepted` the moment the text
 * changes) never lets `create` fire, mirroring `agent_verbs.create`'s own
 * contract that only `accepted=True` writes.
 */
export function canCreateAgent(
  name: string, useWhen: string, useWhenAccepted: boolean, creating: boolean,
): boolean {
  return name.trim().length > 0 && useWhenAccepted && useWhen.trim().length > 0 && !creating;
}
