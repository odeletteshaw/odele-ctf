async function api(path, opts = {}) {
  const headers = { ...opts.headers }
  // FormData 由浏览器自动设置 multipart boundary，不能手动指定 Content-Type。
  if (!(opts.body instanceof FormData)) {
    headers['Content-Type'] = 'application/json'
  }
  const r = await fetch(path, { ...opts, headers })
  if (!r.ok) {
    const j = await r.json().catch(() => ({}))
    throw new Error(j.error || j.detail || r.statusText)
  }
  return r.json()
}

export const listSessions = () => api('/api/sessions')
export const getSession = (id) => api(`/api/sessions/${id}`)
export const getStatus = () => api('/api/status')
export const getPlatformStatus = () => api('/api/platform/status')
export const getSlots = () => api('/api/autosolve/slots')

export const startAutosolve = (body) => api('/api/autosolve/start', { method: 'POST', body: JSON.stringify(body) })
export const stopAutosolve = () => api('/api/autosolve/stop', { method: 'POST' })
export const stopDirection = (direction) => api('/api/autosolve/stop_direction', { method: 'POST', body: JSON.stringify({ direction }) })
export const stopSession = (id) => api(`/api/sessions/${id}/stop`, { method: 'POST' })
export const deleteSession = (id) => api(`/api/sessions/${id}/delete`, { method: 'POST' })
export const retrySession = (id) => api(`/api/sessions/${id}/retry`, { method: 'POST' })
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
export const getMemoryLessons = () => api('/api/memory/lessons')
export const deleteMemoryLesson = (id) => api(`/api/memory/lessons/${id}`, { method: 'DELETE' })
export const approveSession = (id, node, approved) =>
  api(`/api/sessions/${id}/approve`, { method: 'POST', body: JSON.stringify({ node, approved }) })
export const sendGuidance = (id, text) =>
  api(`/api/sessions/${id}/guidance`, { method: 'POST', body: JSON.stringify({ text }) })
export const sendReply = (id, text) =>
  api(`/api/sessions/${id}/reply`, { method: 'POST', body: JSON.stringify({ text }) })

export default api
