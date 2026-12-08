import assert from 'node:assert/strict'
import test from 'node:test'
import {panelBody,validatePanelSources} from '../src/content/guide-source.mjs'
test('guide source contract rejects a missing panel or missing body',()=>{
 assert.throws(()=>validatePanelSources([{panels:['not-a-real-panel']}]),/Guide source missing info panel/)
 assert.throws(()=>panelBody('Memory','\n## Memory\n\n**Title:** Memory\n\n---'),/Guide source missing info panel/)
 assert.match(panelBody('Memory'),/dreamer/i)
})
test('guide source accepts the app copy file spelling an area separator either way',()=>{
 const doc='\n## Extensions · Surfaces\n\n**Title:** Surfaces\n\n**Body:**\n\nA surface body.\n\n---\n\n## Extensions — Agents\n\n**Body:**\n\nAn agent body.\n\n---\n'
 assert.equal(panelBody('Extensions — Surfaces',doc),'A surface body.')
 assert.equal(panelBody('Extensions · Agents',doc),'An agent body.')
 assert.throws(()=>panelBody('Extensions — Surfaces extra',doc),/Guide source missing info panel/)
})
