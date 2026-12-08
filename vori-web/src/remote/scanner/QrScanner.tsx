/**
 * The camera view on the remote landing screen (remote PWA §4.2): the
 * rear camera, drawn frame by frame into an offscreen canvas, each frame
 * handed to jsQR. The first successful decode wins — the loop stops and
 * the camera track is stopped with it, because a live camera on a screen
 * nobody is scanning with is the kind of thing a phone's status bar
 * tells on you for.
 *
 * jsQR rather than @zxing/browser: one format is needed, jsQR is ~26 KB
 * with no dependencies, and it is a pure function over ImageData — this
 * file owns the <video>, the canvas and the rAF tick, the same way
 * rtc.ts owns its own <audio> element and its own stats loop rather than
 * handing a media element to a library.
 *
 * The frame is downscaled to at most DECODE_MAX_EDGE before decoding: a
 * 1280x720 rear-camera frame is four times the pixels jsQR needs to find
 * a code held at arm's length, and the decode has to finish inside a
 * frame budget on a phone.
 */

import { useEffect, useRef, useState } from 'react';
import jsQR from 'jsqr';

/** Longest edge, in pixels, of the frame actually handed to jsQR. */
const DECODE_MAX_EDGE = 640;

/** Why there is no picture. Both are the user's to fix, not ours. */
export type ScannerFault = 'denied' | 'unavailable';

export function QrScanner({
  onDecoded,
  onFault,
}: {
  /**
   * The raw decoded string. Return true to accept it — the loop and the
   * camera stop there. Return false and the camera keeps looking: a QR
   * code that isn't vori's is not a reason to end the scan.
   */
  onDecoded: (text: string) => boolean;
  onFault?: (fault: ScannerFault) => void;
}) {
  const videoRef = useRef<HTMLVideoElement>(null);
  const [live, setLive] = useState(false);
  // Callbacks in refs: a parent that re-renders with a fresh closure must
  // not tear the camera down and ask for permission again.
  const decoded = useRef(onDecoded);
  decoded.current = onDecoded;
  const faulted = useRef(onFault);
  faulted.current = onFault;

  useEffect(() => {
    let stream: MediaStream | null = null;
    let frame = 0;
    let stopped = false;
    let refused: string | null = null;
    const canvas = document.createElement('canvas');
    const ctx = canvas.getContext('2d', { willReadFrequently: true });

    const stop = () => {
      stopped = true;
      cancelAnimationFrame(frame);
      stream?.getTracks().forEach((t) => t.stop());
      stream = null;
    };

    const tick = () => {
      const video = videoRef.current;
      if (stopped || !video || !ctx) return;
      const w = video.videoWidth;
      const h = video.videoHeight;
      if (w > 0 && h > 0) {
        const scale = Math.min(1, DECODE_MAX_EDGE / Math.max(w, h));
        canvas.width = Math.round(w * scale);
        canvas.height = Math.round(h * scale);
        ctx.drawImage(video, 0, 0, canvas.width, canvas.height);
        const image = ctx.getImageData(0, 0, canvas.width, canvas.height);
        const found = jsQR(image.data, image.width, image.height, { inversionAttempts: 'attemptBoth' });
        // A rejected code stays in frame and re-decodes every tick, so it
        // is remembered and only offered once.
        if (found?.data && found.data !== refused) {
          if (decoded.current(found.data)) {
            stop();
            return;
          }
          refused = found.data;
        }
      }
      frame = requestAnimationFrame(tick);
    };

    void (async () => {
      if (!navigator.mediaDevices?.getUserMedia) {
        faulted.current?.('unavailable');
        return;
      }
      try {
        stream = await navigator.mediaDevices.getUserMedia({
          video: { facingMode: 'environment' },
          audio: false,
        });
      } catch (err) {
        // NotAllowedError is the tap on "Don't Allow"; SecurityError is an
        // insecure origin. Everything else (no camera, camera held by
        // another app) is the same story to the person holding the phone.
        const name = (err as { name?: string } | null)?.name;
        faulted.current?.(name === 'NotAllowedError' || name === 'SecurityError' ? 'denied' : 'unavailable');
        return;
      }
      if (stopped) {
        // unmounted while the permission sheet was up
        stream.getTracks().forEach((t) => t.stop());
        return;
      }
      const video = videoRef.current;
      if (!video) return;
      video.srcObject = stream;
      try {
        await video.play();
      } catch {
        // Autoplay refusal on a muted, inline video is not something this
        // codebase has seen; the loop below still runs off whatever frames
        // the element does produce.
      }
      if (stopped) return;
      setLive(true);
      frame = requestAnimationFrame(tick);
    })();

    return stop;
  }, []);

  return (
    <div className="relative w-full overflow-hidden rounded-sm border border-line bg-sunken" style={{ aspectRatio: '1 / 1' }}>
      <video
        ref={videoRef}
        muted
        playsInline
        // the picture arrives a beat after the permission grant; fading it
        // in is gentler than a black box snapping to a room
        className="h-full w-full object-cover"
        style={{
          opacity: live ? 1 : 0,
          transition: `opacity var(--dur-enter) var(--ease-enter)`,
        }}
      />
    </div>
  );
}
