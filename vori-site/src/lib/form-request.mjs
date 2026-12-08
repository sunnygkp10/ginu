/** The exact EnquiriesFn transport contract. A 2xx response is not enough:
 * the Lambda confirms a write only with JSON whose `ok` is literally true. */
export async function postEnquiry({ endpoint, method, payload, signal }, request = fetch) {
  const response = await request(endpoint, {
    method,
    headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
    credentials: 'same-origin',
    body: JSON.stringify(payload),
    signal,
  })
  const data = await response.json().catch(() => null)
  if (!response.ok || data?.ok !== true) throw new Error('Submission not confirmed')
  return data
}
