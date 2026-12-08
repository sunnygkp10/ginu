// Item 95 closed the accepted bar waveform. Retire the withdrawn 46/86 tests
// instead of resurrecting their deleted geometry modules to satisfy imports.
import test from 'node:test'
import assert from 'node:assert/strict'
import {readFileSync,existsSync} from 'node:fs'
const read=file=>readFileSync(new URL('../src/'+file,import.meta.url),'utf8')
const component=read('components/VoicePulse.astro'),script=read('scripts/pulse.ts')
test('the accepted waveform remains a 56-bar canvas in its own band',()=>{
 assert.match(script,/BARS = 56/)
 assert.match(component,/<canvas class="pulse-wave"/)
 assert.match(component,/position:relative/)
 assert.doesNotMatch(component,/<svg|<button/)
})
test('the withdrawn travelling-trace modules stay deleted',()=>{
 for(const file of ['lib/voice-form.mjs','lib/voice-signal.mjs'])assert.equal(existsSync(new URL('../src/'+file,import.meta.url)),false)
})
test('the accepted voice signal still drives the headline glow',()=>{
 assert.match(script,/setProperty\('--pulse-level', current\.toFixed\(3\)\)/)
})
test('reduced motion, hidden tabs and visibility remain stop conditions',()=>{
 assert.match(script,/prefers-reduced-motion: reduce/)
 assert.match(script,/visible && !reduced\.matches && !document\.hidden/)
 assert.match(script,/IntersectionObserver/)
 assert.match(script,/addEventListener\('visibilitychange', update\)/)
})
test('the voice remains decorative and has no microphone or media controls',()=>{
 assert.match(component,/data-voice-pulse aria-hidden="true"/)
 assert.doesNotMatch(script,/getUserMedia|AudioContext|MediaRecorder/)
 assert.doesNotMatch(component,/<button|<audio|<video/)
})
