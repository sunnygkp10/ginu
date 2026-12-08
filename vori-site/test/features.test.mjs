import assert from 'node:assert/strict'
import test from 'node:test'
import {features} from '../src/content/features.mjs'

test('the feature list names everything Ginu includes and nothing planned or paid',()=>{
 assert.deepEqual(features.map(row=>row.id),['voice','interrupt','engine','desktop','work','delegation','attention','memory','dreamer','scratchpad','shell','vocabulary','skills','agents','surfaces','integrations','triggers','workflows','packs','remote','commercial'])
 for(const row of features){
  assert.ok(row.label&&row.note,`${row.id} needs a label and a note`)
  assert.doesNotMatch(`${row.label} ${row.note}`,/\b(Pro|Plus|planned)\b/i,`${row.id} implies a plan or a future charge`)
 }
})
