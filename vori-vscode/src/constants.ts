// Every value here is one decision, held in one place.

/** The Marketplace publisher. A placeholder until the organisation-level ID
 *  exists (design §10, answer 4): the real one is this one line, in T25,
 *  plus `publisher` in package.json — scripts/package.mjs checks they agree. */
export const PUBLISHER = "vori-dev";
export const EXTENSION_NAME = "vori";
export const EXTENSION_ID = `${PUBLISHER}.${EXTENSION_NAME}`;

export const VIEW_ID = "vori.chat";
/** The left activity-bar entry: a launcher (or, on an older VS Code, the chat). */
export const LAUNCHER_VIEW_ID = "vori.launcher";
export const DEFAULT_PORT = 8765;

/** Where people get vori when it isn't installed. The apex, not beta: a
 *  VSIX outlives a temporary host. */
export const DOWNLOAD_URL = "https://vori.dev";

/** The act that says an engine can serve a VS Code chat (design §6.2). */
export const REQUIRED_ACT = "ide_open";

// Deadlines (design §6.3, §9). Every wait has one.
export const HEALTH_TIMEOUT_MS = 500;
export const HELLO_TIMEOUT_MS = 3_000;
export const OWN_LAUNCH_DEADLINE_MS = 90_000;
export const OTHER_LAUNCH_DEADLINE_MS = 60_000;
export const LAUNCH_POLL_MS = 500;
/** A lock older than our own deadline belongs to a launch that is over. */
export const LOCK_STALE_MS = OWN_LAUNCH_DEADLINE_MS;
/** The framed page must say `ready` within this, or the webview blocked it. */
export const IFRAME_READY_MS = 10_000;
/** Connected: how often /health is re-read, and how long it may stay silent
 *  before the panel says vori stopped (the page's own reconnect backoff is
 *  about 60 s, design §2.4). */
export const CONNECTED_POLL_MS = 5_000;
export const STOPPED_AFTER_MS = 60_000;
