/** Plain-word labels for the Part column of Engine › Diagnostics.
 *
 * The keys are the backend's ids — inference roles (`vori/inference/roles.py`
 * `ROLES`), OS services (`vori/platform/services.py` `SERVICES`) and the
 * audio health components (`audio_health`). The keys are never shown and
 * never change; only the label is. An id with no entry here shows as the
 * raw id, so a part the backend adds later is still visible.
 */
const PART_LABELS: Readonly<Record<string, string>> = {
  // inference roles
  stt: 'Speech recognition',
  tts: 'Voice',
  vad: 'Speech detection',
  turn: 'End-of-turn detection',
  addressing: 'Address detection',
  fingerprint: 'Voice match',
  embedding: 'Memory search',
  // OS services
  keep_awake: 'Keep awake',
  autostart: 'Start at login',
  device_changes: 'Audio device changes',
  secrets: 'Saved credentials',
  file_lock: 'One copy at a time',
  mic_permission: 'Microphone permission',
  terminal: 'Built-in terminal',
  audio: 'Microphone and speaker',
  // audio health components
  aec: 'Echo cancellation',
};

/** The plain label for a part id, or the id itself when it has none. */
export function partLabel(id: string): string {
  return Object.prototype.hasOwnProperty.call(PART_LABELS, id) ? PART_LABELS[id] : id;
}
