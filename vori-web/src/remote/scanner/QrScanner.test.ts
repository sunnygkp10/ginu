/**
 * The QR scanner's handling of inverted codes (light modules on dark
 * background), which the Mac terminal prints when showing pairing QRs.
 * jsQR with attemptBoth can decode both normal and inverted polarities,
 * while dontInvert mode cannot.
 */
import { describe, expect, test } from 'vitest';
import jsQR from 'jsqr';
import QRCode from 'qrcode';

/**
 * Generate a valid QR code at 5x scale (105x105 pixels from a 21x21 module code).
 * This size is necessary for jsQR to reliably recognize and decode the pattern.
 */
function createScaledQRData(text: string): Uint8ClampedArray {
  const qr = QRCode.create(text);
  const matrix = qr.modules;
  const scale = 5;
  const scaledSize = matrix.size * scale;
  const data = new Uint8ClampedArray(scaledSize * scaledSize * 4);

  for (let y = 0; y < matrix.size; y++) {
    for (let x = 0; x < matrix.size; x++) {
      const isBlack = matrix.data[y * matrix.size + x];
      const color = isBlack ? 0 : 255;

      // Fill the 5x5 block for this module
      for (let sy = 0; sy < scale; sy++) {
        for (let sx = 0; sx < scale; sx++) {
          const idx = ((y * scale + sy) * scaledSize + (x * scale + sx)) * 4;
          data[idx] = color;     // R
          data[idx + 1] = color; // G
          data[idx + 2] = color; // B
          data[idx + 3] = 255;   // A
        }
      }
    }
  }

  return data;
}

/**
 * Invert the polarity of QR data: swap black and white pixels.
 */
function invertQRData(data: Uint8ClampedArray): Uint8ClampedArray {
  const inverted = new Uint8ClampedArray(data.length);
  for (let i = 0; i < data.length; i += 4) {
    inverted[i] = 255 - data[i];         // R
    inverted[i + 1] = 255 - data[i + 1]; // G
    inverted[i + 2] = 255 - data[i + 2]; // B
    inverted[i + 3] = data[i + 3];       // A unchanged
  }
  return inverted;
}

describe('QrScanner inverted QR handling', () => {
  test('jsQR with dontInvert fails on inverted codes', () => {
    const normal = createScaledQRData('test');
    const inverted = invertQRData(normal);

    // dontInvert mode won't find anything in the inverted data
    const result = jsQR(inverted, 105, 105, { inversionAttempts: 'dontInvert' });
    expect(result).toBeNull();
  });

  test('jsQR with attemptBoth decodes inverted codes', () => {
    const normal = createScaledQRData('test');
    const inverted = invertQRData(normal);

    // attemptBoth should find the inverted code by trying both polarities
    const result = jsQR(inverted, 105, 105, { inversionAttempts: 'attemptBoth' });
    expect(result).not.toBeNull();
    expect(result?.data).toBe('test');
  });

  test('jsQR with attemptBoth still decodes normal codes', () => {
    const normal = createScaledQRData('test');

    const result = jsQR(normal, 105, 105, { inversionAttempts: 'attemptBoth' });
    expect(result).not.toBeNull();
    expect(result?.data).toBe('test');
  });
});
