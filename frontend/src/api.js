async function api(path, opts = {}) {
  const headers = { ...opts.headers }
  // FormData 由浏览器自动设置 multipart boundary，不能手动指定 Content-Type。
  if (!(opts.body instanceof FormData)) {
    headers['Content-Type'] = 'application/json'
  }
  const r = await fetch(path, { ...opts, headers })
  if (!r.ok) {
    const j = await r.json().catch(() => ({}))
    const detail = Array.isArray(j.detail) ? j.detail.map(d => d.msg).join(' · ') : j.detail
    throw Object.assign(new Error(j.error || detail || r.statusText), { status: r.status })
  }
  return r.json()
}

export const listSessions = () => api('/api/sessions')
export const getSession = (id, reviews = false) => api(`/api/sessions/${id}${reviews ? "?reviews=true" : ""}`)
export const getSlots = () => api('/api/autosolve/slots')

export const startAutosolve = (body) => api('/api/autosolve/start', { method: 'POST', body: JSON.stringify(body) })
export const stopDirection = (direction) => api('/api/autosolve/stop_direction', { method: 'POST', body: JSON.stringify({ direction }) })
export const stopSession = (id) => api(`/api/sessions/${id}/stop`, { method: 'POST' })
export const deleteSession = (id) => api(`/api/sessions/${id}/delete`, { method: 'POST' })
const checkpoint = p => p ? { run_id: p.run_id, version: p.version } : undefined
export const retrySession = (id, progress) => api(`/api/sessions/${id}/retry`, {
  method: 'POST', body: JSON.stringify({ checkpoint: checkpoint(progress) }),
})
export const batchDelete = () => api('/api/sessions/batch_delete', { method: 'POST' })

export const getConfig = () => api('/api/config')
export const updateConfig = (body) => api('/api/config', { method: 'PUT', body: JSON.stringify(body) })
export const listTokens = () => api('/api/tokens')
export const getTokenStatuses = () => api('/api/tokens/status')
export const releaseAllEnvs = () => api('/api/env/release_all', { method: 'POST' })
export const getDirectionTokens = () => api('/api/direction_tokens')
export const setDirectionTokens = (directionTokens) =>
  api('/api/direction_tokens', { method: 'POST', body: JSON.stringify({ direction_tokens: directionTokens }) })
export const getLlmKeys = () => api('/api/llm_keys')
export const addLlmKey = (key) => api('/api/llm_keys', { method: 'POST', body: JSON.stringify({ key }) })
export const deleteLlmKey = (index) => api(`/api/llm_keys/${index}`, { method: 'DELETE' })
export const setLlmKeyAliases = (aliases) => api('/api/llm_key_aliases', { method: 'POST', body: JSON.stringify({ aliases }) })
export const setLlmKeyDirections = (llmKeyDirections) =>
  api('/api/llm_key_directions', { method: 'POST', body: JSON.stringify({ llm_key_directions: llmKeyDirections }) })
export const addToken = (token) => api('/api/tokens', { method: 'POST', body: JSON.stringify({ token }) })
export const deleteToken = (index) => api(`/api/tokens/${index}`, { method: 'DELETE' })
export const clearFailed = () => api('/api/config/clear_failed', { method: 'POST' })
export const manualSolve = (spec, title) =>
  api('/api/manual', { method: 'POST', body: JSON.stringify({ spec, title }) })
export const getTeam = () => api('/api/team')
export const saveTeam = (members) => api('/api/team', { method: 'POST', body: JSON.stringify({ members }) })
export const getTeamSkills = () => api('/api/team/skills')
export const getSkillContent = (memberIndex, entryIndex) => api(`/api/team/skills/${memberIndex}/${entryIndex}`)
export const getTeamPacks = () => api('/api/team/packs')
export const createTeamRole = (body) => api('/api/team/roles', { method: 'POST', body: JSON.stringify(body) })
export const deleteTeamRole = (id) => api(`/api/team/roles/${encodeURIComponent(id)}`, { method: 'DELETE' })
export const getLibrarySkill = (id) => api(`/api/skills/${encodeURIComponent(id)}`)
export async function getMemoryLessons() {
  const data = await api('/api/memory/lessons', { cache: 'no-store' })
  if (!Array.isArray(data?.lessons) || !data.lessons.every(row =>
    Number.isSafeInteger(row?.id) && typeof row.signal === 'string' && typeof row.action === 'string')) {
    throw new Error('旧版记忆响应格式异常，无法确认记录。')
  }
  return data
}

export async function memoryStatus() {
  let info
  try {
    info = await api('/api/memory/status', { cache: 'no-store' })
  } catch (error) {
    // Old consoles have only the lessons API. Do not mask outages or permission errors.
    if (error.status !== 404) throw error
    const { lessons } = await getMemoryLessons()
    return { mode: 'legacy', api_version: 0, lessons }
  }
  if (!['legacy', 'off', 'p1', 'recovery'].includes(info?.mode) ||
      ('api_version' in info && info.api_version !== 1) ||
      (['p1', 'recovery'].includes(info.mode) &&
        (!Array.isArray(info.jobs) || !Array.isArray(info.unassigned) || typeof info.project !== 'string'))) {
    throw new Error('记忆接口版本或数据格式不兼容，请核对后端版本。')
  }
  return info
}
export const deleteMemoryLesson = (id) => api(`/api/memory/lessons/${id}`, { method: 'DELETE' })
export const approveSession = (id, node, approved) =>
  api(`/api/sessions/${id}/approve`, { method: 'POST', body: JSON.stringify({ node, approved }) })
export const sendGuidance = (id, text, progress) =>
  api(`/api/sessions/${id}/guidance`, { method: 'POST', body: JSON.stringify({ text, checkpoint: checkpoint(progress) }) })
export const sendReply = (id, text) =>
  api(`/api/sessions/${id}/reply`, { method: 'POST', body: JSON.stringify({ text }) })

export default api

export function memoryApi(path, data, method = 'POST') {
  const url = '/api/memory/' + path
  if (!data) return api(url)
  const operation_id = Array.from(crypto.getRandomValues(new Uint32Array(4)), n => n.toString(16).padStart(8, '0')).join('')
  const opts = { method, body: JSON.stringify({ ...data, operation_id }) }
  return api(url, opts).catch(error => {
    if (error instanceof TypeError || error.message.includes('操作超时')) return api(url, opts)
    throw error
  })
}
