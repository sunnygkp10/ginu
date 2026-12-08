import assert from 'node:assert/strict'
import test from 'node:test'
import { resolveApiEndpoint } from '../src/lib/form-config.mjs'
import { postEnquiry } from '../src/lib/form-request.mjs'

const endpoint = '/api/website/enquiries'
const forms = [
  {
    name: 'contact',
    payload: { kind: 'contact', name: 'Website fixture', email: 'fixture@example.test', message: 'A mocked support request.' },
  },
  {
    name: 'download beta',
    payload: { kind: 'beta', email: 'fixture@example.test', consentVersion: 'beta-email-v1', desktop: 'mac', mobile: 'android' },
  },
]

test('the API base is one build-time setting with a same-origin default', () => {
  assert.equal(resolveApiEndpoint(endpoint, ''), endpoint)
  assert.equal(resolveApiEndpoint(endpoint, 'https://mock-api.example.test/base'), `https://mock-api.example.test${endpoint}`)
  assert.throws(() => resolveApiEndpoint(endpoint, 'not a URL'), /absolute URL/)
  assert.throws(() => resolveApiEndpoint(endpoint, 'ftp://mock-api.example.test'), /HTTP\(S\)/)
})

for (const form of forms) {
  test(`${form.name} sends the EnquiriesFn JSON shape and accepts its success response`, async () => {
    let received
    const request = async (url, init) => {
      received = { url, ...init, body: JSON.parse(init.body) }
      return new Response('{"ok":true}', { status: 200, headers: { 'content-type': 'application/json' } })
    }
    const response = await postEnquiry({ endpoint, method: 'POST', payload: form.payload }, request)
    assert.deepEqual(response, { ok: true })
    assert.equal(received.url, endpoint)
    assert.equal(received.method, 'POST')
    assert.equal(received.headers['Content-Type'], 'application/json')
    assert.deepEqual(received.body, form.payload)
  })

  test(`${form.name} rejects a mocked endpoint failure and an unconfirmed 2xx`, async () => {
    const serverFailure = async () => new Response('{"ok":false,"error":"unavailable"}', { status: 503 })
    const unconfirmed = async () => new Response('{"ok":false}', { status: 200 })
    await assert.rejects(postEnquiry({ endpoint, method: 'POST', payload: form.payload }, serverFailure), /not confirmed/)
    await assert.rejects(postEnquiry({ endpoint, method: 'POST', payload: form.payload }, unconfirmed), /not confirmed/)
  })
}
