import assert from 'node:assert/strict'
import { mkdtempSync, writeFileSync, rmSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'
import { run } from '../scripts/check-page-policy.mjs'

for (const html of [
  '<a href="/account">Sign in</a>',
  '<button aria-label="Account menu">Menu</button>',
  '<input type="email" placeholder="Newsletter">',
  '<a href="https://github.com/example">Source</a>',
  '<a href="https://x.com/example">Updates</a>',
  '<div class="chat-widget">Hello</div>',
  '<h1>Enterprise</h1>',
]) {
  test(`page-policy refuses planted forbidden content: ${html}`, () => {
    const dir = mkdtempSync(path.join(os.tmpdir(), 'vori-policy-'))
    try {
      writeFileSync(path.join(dir, 'index.html'), html)
      assert.ok(run({ outDir: dir }).violations.length > 0)
    } finally { rmSync(dir, { recursive: true, force: true }) }
  })
}
test('future-tense account copy is allowed as a sentence, never as a control', () => {
  const dir = mkdtempSync(path.join(os.tmpdir(), 'vori-policy-'))
  try {
    writeFileSync(path.join(dir, 'index.html'), '<p>Accounts do not exist yet. When they do, this is where you will sign in.</p><a href="/#download">Download</a>')
    assert.deepEqual(run({ outDir: dir }).violations, [])
  } finally { rmSync(dir, { recursive: true, force: true }) }
})

test('email capture is limited to the two requested routes and the configured first-party endpoint', async()=>{
 const {mkdirSync}=await import('node:fs')
 const config=JSON.parse((await import('node:fs')).readFileSync(new URL('../forms.json',import.meta.url),'utf8'))
 for(const [route,action,expected]of [['contact',config.endpoint,0],['download',config.endpoint,0],['pricing',config.endpoint,1],['contact','https://third-party.test/form',1]]){
  const dir=mkdtempSync(path.join(os.tmpdir(),'vori-policy-'))
  try{mkdirSync(path.join(dir,route));writeFileSync(path.join(dir,route,'index.html'),`<form action="${action}" method="post"><input type="email"></form>`);assert.equal(run({outDir:dir}).violations.length,expected)}finally{rmSync(dir,{recursive:true,force:true})}
 }
})
