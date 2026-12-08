import { InlineAlert } from '../components/InlineAlert';
import { Card } from '../components/Card';
import { SectionHeader } from '../components/Header';
import { Button } from '../components/Button';
import { PendingButton } from '../components/PendingButton';
import { Presence } from '../components/Presence';
/**
 * The avatar picker (avatar brief): five presets in Ginu's
 * visual language, plus a photo from this machine — open to any user,
 * not reserved for the third who signed in through Apple and got no
 * provider picture at all.
 *
 * The photo never leaves this device: `downscaleToSquareJpeg` (account/
 * avatar.ts) crops and shrinks it in the browser before anything is sent,
 * `vori/avatar.py` writes it under `~/.vori/avatar`, never the vault, and
 * the one-line copy below says so plainly — that sentence is a promise,
 * so nothing here may quietly contradict it (no upload endpoint, no sync).
 */

import { useRef, useState } from 'react';
import { PRESET_IDS, presetDataUrl } from '../avatar/presets';
import {
  downscaleToSquareJpeg, useAvatarPrefs, useCanPickAvatar,
  useClearCustomPhoto, useSetCustomPhoto, useSetPreset,
} from './avatar';

export function AvatarPicker() {
  const canPick = useCanPickAvatar();
  const prefs = useAvatarPrefs();
  const setPreset = useSetPreset();
  const setCustomPhoto = useSetCustomPhoto();
  const clearCustomPhoto = useClearCustomPhoto();
  const input = useRef<HTMLInputElement>(null);
  const [pending, setPending] = useState(false);
  const [operation, setOperation] = useState('');
  const [error, setError] = useState('');

  const choose = (id: string) => {
    if (pending) return;
    setOperation(id); setPending(true); setError('');
    setPreset(id, (ok, why) => { setPending(false); if (!ok) setError(why || 'Could not set that avatar. Try again.'); });
  };

  const pickFile = async (file: File) => {
    setOperation('upload'); setPending(true); setError('');
    try {
      const dataUrl = await downscaleToSquareJpeg(file);
      setCustomPhoto(dataUrl, (ok, why) => { setPending(false); if (!ok) setError(why || 'Could not save that photo. Try again.'); });
    } catch {
      setPending(false);
      setError('That did not look like an image Ginu could use.');
    }
  };

  const remove = () => {
    if (pending) return;
    setOperation('remove'); setPending(true); setError('');
    clearCustomPhoto((ok, why) => { setPending(false); if (!ok) setError(why || 'Could not remove that photo. Try again.'); });
  };

  return (
    <Card as="section" className="profile-avatar" aria-labelledby="profile-avatar-heading">
      <div className="space-y-2xs">
        <SectionHeader id="profile-avatar-heading">Avatar</SectionHeader>
        <p className="text-body text-fg-muted">Shown in the status dot and here. Falls back automatically if a sign-in picture will not load.</p>
      </div>
      <div className="profile-avatar-grid" role="radiogroup" aria-label="Choose a preset avatar">
        {PRESET_IDS.map((id) => (
          <PendingButton pending={pending && operation === id}
            key={id}
            type="button"
            role="radio"
            aria-checked={prefs.choice === 'preset' && prefs.presetId === id}
            aria-label={`${id} preset`}
            disabled={!canPick || pending}
            className="profile-avatar-option"
            onClick={() => choose(id)}
          >
            <img src={presetDataUrl(id)} alt="" width={40} height={40} style={{ borderRadius: 'var(--radius-pill)', display: 'block' }} />
          </PendingButton>
        ))}
        <input
          ref={input}
          type="file"
          accept="image/*"
          hidden
          onChange={(e) => {
            const file = e.target.files?.[0];
            e.target.value = '';
            if (file) void pickFile(file);
          }}
        />
        <Button pending={pending && operation === 'upload'}
          type="button"
          size="touch" variant="secondary" className="inline-flex items-center justify-center gap-sm"
          disabled={!canPick || pending}
          onClick={() => input.current?.click()}
        >
          {pending ? 'Working…' : prefs.choice === 'custom' ? 'Change photo' : 'Upload a photo'}
        </Button>
        {prefs.choice === 'custom' && (
          <Button pending={pending && operation === 'remove'} type="button" size="touch" variant="ghost" className="inline-flex items-center justify-center gap-sm" disabled={!canPick || pending} onClick={remove}>
            Remove photo
          </Button>
        )}
      </div>
      <p className="text-label text-fg-faint">A photo you upload stays on this device — it is never synced or uploaded anywhere.</p>
      <Presence>{!canPick && <p className="text-body text-fg-muted">This server does not support choosing an avatar.</p>}</Presence>
      <Presence>{error && <InlineAlert tone="error" bare className="profile-feedback">{error}</InlineAlert>}</Presence>
    </Card>
  );
}
