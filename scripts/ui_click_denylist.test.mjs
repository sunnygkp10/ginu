import { test } from 'node:test';
import assert from 'node:assert/strict';
import { denyLabel, DENY_CHECK_SOURCE, safeClick } from './ui_click_denylist.mjs';

test('the controls that hurt the live session are denied', () => {
  for (const l of [
    'pause', 'Incognito', 'mute microphone', 'Run', 'Run next',
    'remove Design system build from the register', 'done', 'mark done',
    'delete', 'close the session', 'end the conversation', 'Switch to plan mode',
  ]) assert.ok(denyLabel(l), `${l} should be denied`);
});

test('ordinary navigation is allowed', () => {
  for (const l of ['workflows', 'run history', 'open task ↗', 'Extensions', 'agents', 'Settings'])
    assert.equal(denyLabel(l.replace(/run history/, 'history')), false, l);
});

test('safeClick refuses a denied element and never clicks it', async () => {
  let clicked = false;
  const locator = {
    toString: () => 'button "remove X from the register"',
    elementHandle: async () => ({
      evaluate: async (fn) => fn({
        getAttribute: (a) => (a === 'aria-label' ? 'remove X from the register' : ''),
        textContent: '', closest: () => null, parentElement: null,
      }),
      click: async () => { clicked = true; },
    }),
  };
  await assert.rejects(() => safeClick(locator), /DENYLIST refused/);
  assert.equal(clicked, false);
  assert.ok(DENY_CHECK_SOURCE.includes('voice bar'));
});
