import assert from 'node:assert/strict'
import { memoryStatus } from '../src/api.js'
globalThis.FormData ??= class FormData {}

async function check(responses, expected) {
  const calls = []
  globalThis.fetch = async (url, opts) => {
    assert.equal(opts.method ?? 'GET', 'GET')
    calls.push(url)
    const [status, data] = responses[calls.length - 1]
    return { status, ok: status === 200, json: async () => data }
  }
  if (expected instanceof RegExp) await assert.rejects(memoryStatus(), expected)
  else assert.deepEqual(await memoryStatus(), expected)
  assert.deepEqual(calls, ['/api/memory/status', '/api/memory/lessons'].slice(0, responses.length))
}
for (const mode of ['legacy', 'off', 'p1', 'recovery']) {
  const info = { mode, project: 'demo', unassigned: [], jobs: [] }
  await check([[200, info]], info)
  const current = { ...info, api_version: 1 }
  await check([[200, current]], current)
}
for (const lessons of [[], [{ id: 1, signal: 'sample', action: 'weekly' }]]) {
  await check([[404, {}], [200, { lessons }]], { mode: 'legacy', api_version: 0, lessons })
}
for (const status of [401, 403, 409, 500, 503]) {
  await check([[status, { detail: 'unavailable' }]], /unavailable/)
}
await check([[200, {mode:'legacy', api_version:2}]], /不兼容/)
await check([[200, {mode:'p1'}]], /不兼容/)
await check([[404, {}], [200, {}]], /格式异常/)
await check([[404, {}], [200, { lessons: [{}] }]], /格式异常/)
await check([[404, {}], [503, {detail:'offline'}]], /offline/)
console.log('Memory API compatibility checks passed')
