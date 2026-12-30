import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  Box, Paper, Typography, TextField, Button, Stack, Chip, List, ListItemButton,
  Tabs, Tab, Tooltip, IconButton, MenuItem, Checkbox, FormControlLabel,
} from '@mui/material'
import PlayArrowIcon from '@mui/icons-material/PlayArrow'
import StopIcon from '@mui/icons-material/Stop'
import ReplayIcon from '@mui/icons-material/Replay'
import DeleteIcon from '@mui/icons-material/Delete'
import DeleteSweepIcon from '@mui/icons-material/DeleteSweep'
import SendIcon from '@mui/icons-material/Send'
import RefreshIcon from '@mui/icons-material/Refresh'
import CleaningServicesIcon from '@mui/icons-material/CleaningServices'
import {
  listSessions, getSlots, startAutosolve, stopDirection,
  stopSession, deleteSession, retrySession, batchDelete, manualSolve,
  getTokenStatuses, releaseAllEnvs, getDirectionTokens,
} from '../api.js'
import SessionPage from './SessionPage.jsx'

const DIRECTIONS = ['web', 'pwn', 'crypto', 'misc', 'reverse', 'others']
const MATERIALS = {
  crypto: 'SHA-2 或 SHA-3 的 JSON 测试向量',
  web: '静态网页内容', misc: '文字或表格', forensics: '取证材料',
  ai: '对话文档', reverse: '输入输出样例', pwn: '进程日志',
}
const DIR_LABELS = { forensics: '取证', ai: 'AI 文档', web: 'web', pwn: 'pwn', crypto: 'crypto', misc: 'misc', reverse: 'reverse', others: '其它' }
const ALL = '__all__'

const STATUS = {
  running: { label: '进行中', color: 'warning' },
  preparing: { label: '准备中', color: 'default' },
  solved: { label: '已解', color: 'success' },
  failed: { label: '失败', color: 'error' },
  error: { label: '错误', color: 'error' },
  completed: { label: '已完成', color: 'success' },
  interrupted: { label: '已中断', color: 'warning' },
  cancelled: { label: '已停止', color: 'warning' },
  needs_human: { label: '待人工', color: 'warning' },
}
const FAILED = ['failed', 'error', 'cancelled', 'needs_human']

export default function PlayPage() {
  const [dir, setDir] = useState(ALL)
  const [tab, setTab] = useState('auto')
  const [sessions, setSessions] = useState([])
  const [slots, setSlots] = useState([])
  const [maxn, setMaxn] = useState(1)
  const [diff, setDiff] = useState('')
  const [statusFilter, setStatusFilter] = useState('all')
  const [selectedId, setSelectedId] = useState(null)
  const [manualText, setManualText] = useState('')
  const [textOnly, setTextOnly] = useState(false)
  const [tokenStatuses, setTokenStatuses] = useState([])
  const [selectedToken, setSelectedToken] = useState(null)
  const [dirTokens, setDirTokens] = useState({})

  const refresh = useCallback(async () => {
    try {
      const [ss, sl] = await Promise.all([listSessions(), getSlots()])
      setSessions(ss)
      setSlots(sl)
    } catch { /* transient */ }
  }, [])

  // token 占用/配额状态（whoami 较慢，低频拉取；busy 变化时在 start/stop 后立即补一次）
  const quotaRequest = useRef(0)
  const refreshTokens = useCallback(async (force = false) => {
    const request = ++quotaRequest.current
    try {
      const [r, dt] = await Promise.all([getTokenStatuses(force), getDirectionTokens()])
      if (request !== quotaRequest.current) return
      setTokenStatuses(r.tokens || [])
      setDirTokens(dt.direction_tokens || {})
    } catch { /* transient */ }
  }, [])

  useEffect(() => { refresh() }, [refresh])
  useEffect(() => {
    refreshTokens()
    const timer = setInterval(refreshTokens, 30000)
    return () => clearInterval(timer)
  }, [refreshTokens])
  // 只在还没选过 token 时自动选中第一个可用 token；一旦用户选定就不悄悄改动。
  useEffect(() => {
    if (!tokenStatuses.length || selectedToken != null) return
    const usable = tokenStatuses.filter((t) => t.usable)
    setSelectedToken(usable.length ? usable[0].index : null)
  }, [tokenStatuses, selectedToken])
  useEffect(() => {
    let ws
    function connect() {
      const proto = location.protocol === 'https:' ? 'wss' : 'ws'
      ws = new WebSocket(`${proto}://${location.host}/ws`)
      ws.onmessage = (e) => { if (JSON.parse(e.data).type === 'changed') refresh() }
      ws.onclose = () => setTimeout(connect, 2000)
    }
    connect()
    const timer = setInterval(refresh, 5000)
    return () => { clearInterval(timer); if (ws) ws.close() }
  }, [refresh])

  // 会话按方向 + 手动/打题过滤；「全部」= 跨方向全部题目（不分手动/打题）
  const dirSessions = useMemo(() => {
    if (dir === ALL) return sessions
    return sessions.filter((s) => s.category === dir
      && (tab === 'auto' ? !s.manual : s.manual))
  }, [sessions, dir, tab])

  const visible = useMemo(() => {
    return dirSessions
      .filter((s) => statusFilter === 'all' || s.status === statusFilter)
      .sort((a, b) => (b.updated_ts - a.updated_ts) || (b.created_ts - a.created_ts))
  }, [dirSessions, statusFilter])

  useEffect(() => {
    if (!visible.some((s) => s.id === selectedId)) {
      setSelectedId(visible.length ? visible[0].id : null)
    }
  }, [visible, selectedId])

  const deletable = visible.filter((s) => !s.manual && s.category === dir &&
    ['failed', 'error', 'cancelled'].includes(s.status) && !s.is_running)
  const deleteVisible = async () => {
    const ids = deletable.map((s) => s.id)
    if (!ids.length || !window.confirm(
      `永久删除当前列表中 ${ids.length} 条${DIR_LABELS[dir] || dir}方向的失败、出错或已停止任务？此操作无法撤销。`
    )) return
    try {
      await batchDelete(dir, ids)
    } catch (e) {
      alert('删除失败，请刷新后重新选择。' + e.message)
    } finally {
      await refresh()
    }
  }

  const act = (fn) => (e) => { e.stopPropagation(); fn() }

  // 打题：打选中方向，用选中的 token（不可用的 token 已在 UI 禁用）；方向绑定了固定 token 则用它
  const doStart = async () => {
    const pinned = dirTokens[dir]
    const tok = pinned != null ? [pinned] : (selectedToken != null ? [selectedToken] : [])
    try {
      await startAutosolve({
        directions: [dir], max: maxn,
        difficulty: diff ? { 简单: 'Easy', 中等: 'Medium', 困难: 'Hard' }[diff] : null,
        tokens: tok,
      })
      await refresh()
      await refreshTokens()
    } catch (e) { alert('启动失败: ' + e.message) }
  }

  const doStopDir = async () => {
    try {
      await stopDirection(dir)
      await refresh()
      await refreshTokens()
    } catch (e) { alert('停止失败: ' + e.message) }
  }

  // 手动释放所有未在使用的容器环境（清泄漏/陈旧槽位），然后重新拉取 token 状态
  const doReleaseEnvs = async () => {
    try {
      const r = await releaseAllEnvs()
      await refreshTokens(true)
      alert(`已请求释放 ${r.released ?? 0} 个环境，token 状态已刷新`)
    } catch (e) { alert('释放失败: ' + e.message) }
  }

  // 手动解题：一段话里提取 URL + 附件绝对路径，方向用左侧选中的
  const doManual = async () => {
    const literal = (textOnly && MATERIALS[dir]) || (dir === 'crypto' && manualText.trim().startsWith('{'))
    const text = literal ? manualText : manualText.trim()
    if (!text.trim()) { alert('请先输入题目或材料'); return }
    const urls = literal ? [] : text.match(/https?:\/\/[^\s"'<>]+/g) || []
    const paths = literal ? [] : text.match(/(?:\/(?:Users|home|root)\/|~\/)[^\s"'<>]+/g) || []
    if (!MATERIALS[dir] && !urls.length && !paths.length) {
      alert('没识别到 URL 或附件绝对路径（URL 以 http(s):// 开头，附件以 /Users/ 或 ~/ 开头）')
      return
    }
    const spec = {
      kind: 'custom', category: dir, urls,
      description: text, attachments: paths, manual: true,
    }
    const title = urls[0] ? urls[0].split('/')[2] : (paths[0] || dir)
    try {
      await manualSolve(spec, title)
      setManualText('')
      await refresh()
    } catch (e) { alert('启动失败: ' + e.message) }
  }

  const dirRunning = slots.some((s) => s.direction === dir && s.running)
  const pinnedToken = dirTokens[dir]
  const effectiveToken = pinnedToken != null ? pinnedToken : selectedToken
  const selectedUsable = tokenStatuses.some((t) => t.index === effectiveToken && t.usable)

  const slotText = slots
    .filter((s) => s.direction === dir)
    .map((s) => `t${s.token_index} ${s.done}/${s.max} ${s.running ? s.phase + (s.current_title ? ':' + s.current_title : '') : '停'}`)
    .join(' | ')

  return (
    <Box sx={{ display: 'flex', gap: 2, height: 'calc(100vh - 96px)', minHeight: 560 }}>
      {/* ---- 左侧：方向菜单 ---- */}
      <Paper sx={{ width: 120, flexShrink: 0, display: 'flex', flexDirection: 'column', minHeight: 0 }}>
        <Typography variant="caption" color="text.secondary" sx={{ px: 1.5, py: 1 }}>方向</Typography>
        <List dense sx={{ flex: 1, overflow: 'auto', px: 1 }}>
          <ListItemButton key={ALL} selected={dir === ALL} onClick={() => setDir(ALL)}
            sx={{ borderRadius: 1, mb: 0.25, flexDirection: 'column', alignItems: 'stretch', px: 1.5, py: 0.5 }}>
            <Typography variant="body2" sx={{ fontWeight: dir === ALL ? 700 : 400 }}>
              全部
            </Typography>
            <Typography variant="caption" color="text.secondary">{sessions.length} 题</Typography>
          </ListItemButton>
          {[...DIRECTIONS, 'forensics', 'ai'].map((d) => {
            const manual = !DIRECTIONS.includes(d) || tab === 'manual'
            const n = sessions.filter((s) => s.category === d && Boolean(s.manual) === manual).length
            return (
              <ListItemButton key={d} selected={d === dir} onClick={() => {
                setDir(d)
                if (!DIRECTIONS.includes(d)) setTab('manual')
              }}
                sx={{ borderRadius: 1, mb: 0.25, flexDirection: 'column', alignItems: 'stretch', px: 1.5, py: 0.5 }}>
                <Typography variant="body2" sx={{ fontWeight: d === dir ? 700 : 400 }}>
                  {DIR_LABELS[d] || d}
                </Typography>
                <Typography variant="caption" color="text.secondary">{n} 题</Typography>
              </ListItemButton>
            )
          })}
        </List>
      </Paper>

      {/* ---- 中：tab + 会话列表 ---- */}
      <Paper sx={{ width: 400, flexShrink: 0, display: 'flex', flexDirection: 'column', minHeight: 0 }}>
        {dir !== ALL && (
          <Tabs value={tab} onChange={(e, v) => setTab(v)} variant="fullWidth"
            sx={{ borderBottom: '1px solid', borderColor: 'divider' }}>
            <Tab label="CTF 打题" value="auto" disabled={!DIRECTIONS.includes(dir)} />
            <Tab label="手动解题" value="manual" />
          </Tabs>
        )}
        <Box sx={{ p: 1.5, borderBottom: '1px solid', borderColor: 'divider' }}>
          {dir === ALL ? (
            <Typography variant="caption" color="text.secondary">
              全部题目（跨所有方向），仅浏览。
            </Typography>
          ) : tab === 'auto' ? (
            <Stack direction="column" spacing={1}>
              <Stack direction="row" spacing={1}>
                <TextField select size="small" fullWidth
                  label={pinnedToken != null ? `使用 token（已绑定 #${pinnedToken}）` : '使用 token'}
                  value={pinnedToken != null ? pinnedToken : (selectedToken ?? '')}
                  disabled={pinnedToken != null}
                  onChange={(e) => setSelectedToken(e.target.value === '' ? null : parseInt(e.target.value, 10))}>
                  {tokenStatuses.map((t) => (
                    <MenuItem key={t.index} value={t.index} disabled={!t.usable}>
                      #{t.index} {t.hint}{t.busy ? ' · 使用中' : t.quota_full ? ' · 配额满' : ''}
                    </MenuItem>
                  ))}
                  {!tokenStatuses.length && <MenuItem value="" disabled>加载 token…</MenuItem>}
                </TextField>
                <TextField select size="small" label="难度" value={diff}
                  onChange={(e) => setDiff(e.target.value)} sx={{ width: 92 }}>
                  <MenuItem value="">不限</MenuItem>
                  <MenuItem value="简单">简单</MenuItem>
                  <MenuItem value="中等">中等</MenuItem>
                  <MenuItem value="困难">困难</MenuItem>
                </TextField>
                <Tooltip title="重新检查 token 状态（whoami 配额）">
                  <IconButton size="small" onClick={() => refreshTokens(true)}>
                    <RefreshIcon fontSize="small" />
                  </IconButton>
                </Tooltip>
                <Tooltip title="释放所有未在使用的容器环境（清泄漏/陈旧槽位）">
                  <IconButton size="small" onClick={doReleaseEnvs}>
                    <CleaningServicesIcon fontSize="small" />
                  </IconButton>
                </Tooltip>
              </Stack>
              <Stack direction="row" spacing={1}>
                <Button fullWidth variant="contained" size="small"
                  startIcon={dirRunning ? <StopIcon /> : <PlayArrowIcon />}
                  onClick={dirRunning ? doStopDir : doStart}
                  disabled={!dirRunning && !selectedUsable}>
                  {dirRunning ? `停止 ${DIR_LABELS[dir] || dir} 方向` : `打 ${DIR_LABELS[dir] || dir} 方向`}
                </Button>
                <TextField select size="small" label="题数" value={maxn}
                  onChange={(e) => setMaxn(parseInt(e.target.value, 10) || 1)} sx={{ width: 76 }}>
                  {[1, 5, 10, 50].map((n) => <MenuItem key={n} value={n}>{n}</MenuItem>)}
                </TextField>
                <Tooltip title={`删除当前列表中失败、出错或已停止的任务（${deletable.length}）`}>
                  <span><IconButton color="error" size="small" disabled={!deletable.length}
                    aria-label="删除当前列表中的失败任务" onClick={deleteVisible}>
                    <DeleteSweepIcon />
                  </IconButton></span>
                </Tooltip>
              </Stack>
            </Stack>
          ) : (
            <Stack direction="column" spacing={1}>
              <Typography variant="caption" color="text.secondary">
                {MATERIALS[dir] ? `可粘贴${MATERIALS[dir]}，或提供本地附件绝对路径。` : '请输入 URL 或本地附件绝对路径。'}
              </Typography>
              {MATERIALS[dir] && <FormControlLabel
                control={<Checkbox size="small" checked={textOnly} onChange={e => setTextOnly(e.target.checked)} />}
                label="仅分析粘贴的原文，不识别其中的网址或文件路径" />}
              {dir === 'crypto' && <Typography variant="caption" color="text.secondary">
                仅核对 algorithm、message 和 expected_hex。可选 encoding 为 utf-8、hex 或 base64。不会提交 Flag。
              </Typography>}
              <TextField fullWidth size="small" multiline minRows={3}
                placeholder={MATERIALS[dir] && textOnly ? '粘贴原文，保留空格和换行' : '题目描述或附件路径'}
                value={manualText} onChange={(e) => setManualText(e.target.value)} />
              <Button fullWidth variant="contained" size="small" startIcon={<SendIcon />} onClick={doManual}>
                开始解题
              </Button>
            </Stack>
          )}
          <Stack direction="row" spacing={0.5} sx={{ mt: 1, flexWrap: 'wrap' }} useFlexGap>
            <Chip size="small" label="全部"
              onClick={() => setStatusFilter('all')}
              variant={statusFilter === 'all' ? 'filled' : 'outlined'}
              color={statusFilter === 'all' ? 'primary' : 'default'} />
            {Object.entries(STATUS).map(([key, st]) => (
              <Chip key={key} size="small" label={st.label}
                onClick={() => setStatusFilter(key)}
                variant={statusFilter === key ? 'filled' : 'outlined'}
                color={statusFilter === key ? st.color : 'default'} />
            ))}
          </Stack>
          <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mt: 0.75 }}>
            {visible.length} / {dirSessions.length} 个任务{slotText ? ` · ${slotText}` : ''}
          </Typography>
        </Box>

        <List dense sx={{ flex: 1, overflow: 'auto', px: 1, py: 1 }}>
          {visible.map((s) => {
            const st = STATUS[s.status] || { label: s.status, color: 'default' }
            const selected = s.id === selectedId
            return (
              <ListItemButton key={s.id} selected={selected} onClick={() => setSelectedId(s.id)}
                sx={{
                  borderRadius: 1, mb: 0.5, flexDirection: 'column', alignItems: 'stretch',
                  '&:hover .rowActions': { opacity: 1 },
                }}>
                <Stack direction="row" spacing={0.75} alignItems="center">
                  <Typography variant="caption" color="text.secondary">#{s.id}</Typography>
                  <Chip size="small" label={s.category} variant="outlined" sx={{ height: 18 }} />
                  <Box sx={{ flex: 1 }} />
                  <Chip size="small" label={st.label} color={st.color} sx={{ height: 20 }} />
                </Stack>
                <Typography variant="body2" noWrap title={s.title}
                  sx={{ mt: 0.5, fontWeight: selected ? 600 : 400 }}>
                  {s.title || '（未命名）'}
                </Typography>
                <Stack direction="row" spacing={0.5} alignItems="center" sx={{ mt: 0.5 }}>
                  {s.pending_approvals > 0 && (
                    <Chip size="small" color="warning" sx={{ height: 18 }} label={`待审批 ${s.pending_approvals}`} />
                  )}
                  {s.pending_mentions > 0 && (
                    <Chip size="small" color="info" sx={{ height: 18 }} label={`@你 ${s.pending_mentions}`} />
                  )}
                  <Typography variant="caption" color="text.secondary">更新 {s.updated_at || s.created_at || '—'}</Typography>
                  <Box sx={{ flex: 1 }} />
                  <Stack direction="row" spacing={0.25} className="rowActions" sx={{ opacity: 0, transition: 'opacity .15s' }}>
                    {s.is_running
                      ? <Tooltip title="停止"><IconButton size="small" color="error" onClick={act(() => stopSession(s.id).then(refresh))}><StopIcon fontSize="small" /></IconButton></Tooltip>
                      : !s.memory_task && FAILED.includes(s.status) && <Tooltip title="重试"><IconButton size="small" onClick={act(() => retrySession(s.id).then(refresh))}><ReplayIcon fontSize="small" /></IconButton></Tooltip>}
                    <Tooltip title="删除"><IconButton size="small" color="error" onClick={act(() => deleteSession(s.id).then(refresh))}><DeleteIcon fontSize="small" /></IconButton></Tooltip>
                  </Stack>
                </Stack>
              </ListItemButton>
            )
          })}
          {!visible.length && (
            <Typography color="text.secondary" sx={{ p: 2, textAlign: 'center' }}>没有匹配的任务</Typography>
          )}
        </List>
      </Paper>

      {/* ---- 右：选中任务详情 ---- */}
      <Box sx={{ flex: 1, minWidth: 0 }}>
        <SessionPage key={selectedId ?? 'none'} id={selectedId} embedded />
      </Box>
    </Box>
  )
}
