import { lazy, Suspense, useCallback, useEffect, useRef, useState } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import {
  Paper, Typography, Box, Stack, Chip, Button, IconButton, Tooltip, Alert,
  Tabs, Tab, Divider, TextField, Avatar, LinearProgress,
} from '@mui/material'
import ArrowBackIcon from '@mui/icons-material/ArrowBack'
import SendIcon from '@mui/icons-material/Send'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { getSession, approveSession, sendGuidance, sendReply, retrySession, adoptSession } from '../api.js'
import FlowGraph from '../components/FlowGraph.jsx'

const ReportDetail = lazy(() => import('./ReportPage.jsx').then(m => ({ default:m.ReportDetail })))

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
  idle: { label: '待命', color: 'default' },
}

// A14 独立审核结论（审核单 verdict ∈ pass / return / pending）。
const REVIEW_VERDICT = {
  pass: { label: '通过', color: 'success' },
  return: { label: '退回', color: 'error' },
  pending: { label: '待确认', color: 'warning' },
}

const AVATAR_COLORS = ['#4caf8f', '#5c8df6', '#c17bf0', '#e0a458',
  '#e06c75', '#56b6c2', '#a3be8c', '#d08770']

function colorFor(name = '') {
  let hash = 0
  for (const ch of name) hash = (hash * 31 + (ch.codePointAt(0) || 0)) >>> 0
  return AVATAR_COLORS[hash % AVATAR_COLORS.length]
}

function RoleAvatar({ name, size = 30 }) {
  return (
    <Avatar sx={{
      width: size, height: size, bgcolor: colorFor(name),
      color: '#0f1218', fontSize: 13, fontWeight: 700, flexShrink: 0,
    }}>
      {(name || '?').slice(0, 1)}
    </Avatar>
  )
}

function MessageBubble({ m, onReply }) {
  const mine = m.from === '你'
  const targeted = m.to && m.to !== '团队' && m.to !== '你'
  return (
    <Stack direction={mine ? 'row-reverse' : 'row'} spacing={1} alignItems="flex-start">
      <RoleAvatar name={m.from} />
      <Box sx={{ maxWidth: '82%' }}>
        <Stack direction="row" spacing={0.75} alignItems="center" sx={{ mb: 0.35 }}
          justifyContent={mine ? 'flex-end' : 'flex-start'} flexWrap="wrap" useFlexGap>
          <Typography variant="caption" sx={{ fontWeight: 600 }}>{m.from || '系统'}</Typography>
          {targeted ? (
            <Chip
              size="small"
              label={`@${m.to}`}
              onClick={onReply ? () => onReply(m.to) : undefined}
              sx={{
                height: 20, fontWeight: 700, color: '#0f1218',
                bgcolor: colorFor(m.to),
                '& .MuiChip-label': { px: 0.75 },
              }}
            />
          ) : (
            <Typography variant="caption" color="text.secondary">→ {m.to || '团队'}</Typography>
          )}
          {m.kind === 'plan' && <Chip size="small" variant="outlined" label="计划" sx={{ height: 18 }} />}
          {m.kind === 'result' && <Chip size="small" variant="outlined" label="结果" sx={{ height: 18 }} />}
        </Stack>
        <Box sx={{
          px: 1.5, py: 1, borderRadius: 2,
          bgcolor: targeted ? 'rgba(76,175,143,0.12)' : mine ? 'primary.dark' : 'background.paper',
          border: '1px solid',
          borderColor: targeted ? colorFor(m.to) : 'divider',
          boxShadow: targeted ? `inset 3px 0 0 ${colorFor(m.to)}` : 'none',
          fontSize: 14, lineHeight: 1.6, wordBreak: 'break-word',
          '& p': { m: 0, mb: 0.5, whiteSpace: 'pre-wrap' },
          '& h1, & h2, & h3': { fontSize: 14, fontWeight: 700, m: 0, mt: 0.75, mb: 0.25 },
          '& pre': { bgcolor: 'rgba(0,0,0,0.35)', p: 1, borderRadius: 1, overflow: 'auto', fontSize: 12, my: 0.5 },
          '& code': { fontFamily: 'Menlo,monospace', fontSize: '0.9em' },
          '& ul, & ol': { pl: 2.5, m: 0, mb: 0.5 },
          '& blockquote': { borderLeft: '3px solid', borderColor: 'primary.main', ml: 0, pl: 1.5, color: 'text.secondary', my: 0.5 },
          '& table': { borderCollapse: 'collapse', my: 0.5 },
          '& th, & td': { border: '1px solid', borderColor: 'divider', px: 1, py: 0.25 },
        }}>
          {targeted && (
            <Typography variant="caption" sx={{ display: 'block', mb: 0.35, color: colorFor(m.to), fontWeight: 600 }}>
              任务分派给 {m.to}
            </Typography>
          )}
          <ReactMarkdown remarkPlugins={[remarkGfm]}>{m.text}</ReactMarkdown>
        </Box>
      </Box>
    </Stack>
  )
}

const modes = { new: '首次运行', retry: '从头重试', resume: '继续' }
const stepLabels = { pending: '待处理', started: '处理中', confirmed: '已确认', review: '待核对' }
const stepNames = { session: '整轮会话', solve: '解题', report: '题解' }

function ProgressPanel({ data }) {
  const count = data.steps.filter(p => p.status === 'confirmed').length
  const review = data.steps.filter(p => p.status === 'review').length
  return (
    <Box sx={{ mt: 1.5 }}>
      <Stack direction="row" alignItems="center" flexWrap="wrap" gap={1}>
        <Typography variant="body2" fontWeight={600}>{modes[data.mode]} · 已确认 {count}/{data.steps.length}</Typography>
        {review > 0 && <Chip size="small" color="warning" label={review + ' 项待核对'} />}
        <Typography variant="caption" color="text.secondary">
          检查点 v{data.version} · {new Date(data.saved_ms).toLocaleString()}
          {data.parent_version && ' · 继承自 v' + data.parent_version}
        </Typography>
      </Stack>
      <LinearProgress aria-label="已确认进度" variant="determinate" value={100 * count / data.steps.length} sx={{ my: 1 }} />
      <Box component="details">
        <Box component="summary" sx={{ cursor: 'pointer', fontSize: 13 }}>步骤与恢复范围</Box>
        <Stack direction="row" gap={1} flexWrap="wrap" sx={{ my: 1, maxHeight: 120, overflow: 'auto' }}>
          {data.steps.map(p => <Chip key={p.key} size="small" variant="outlined"
            label={(stepNames[p.key] || p.key) + ' · ' + stepLabels[p.status]} />)}
        </Stack>
        <Typography variant="caption">继续仅保留有效确认。未确认步骤需核对，旧对话只供查阅。从头重试清空进度与补充输入。</Typography>
      </Box>
    </Box>
  )
}

export default function SessionPage({ id: propId, embedded = false }) {
  const params = useParams()
  const id = propId ?? params.id
  const navigate = useNavigate()
  const [session, setSession] = useState(null)
  const [starting, setStarting] = useState(false)
  const [error, setError] = useState('')
  const [tab, setTab] = useState(0)
  const [text, setText] = useState('')
  const chatBoxRef = useRef(null)
  const lastScrolledId = useRef(null)

  const reviewing = tab === 4
  const refresh = useCallback(async () => {
    if (!id) { setSession(null); return }
    try {
      setSession(await getSession(id, reviewing))
      setError('')
    } catch (e) {
      setError(e.message)
    }
  }, [id, reviewing])

  useEffect(() => {
    setSession(prev => String(prev?.id) === String(id) ? prev : null)
    refresh()
    const timer = setInterval(refresh, 3000)
    return () => clearInterval(timer)
  }, [refresh])

  // 打开详情时把通话滚到最新一条；只滚一次，不打断用户往上翻历史。
  useEffect(() => {
    if (tab !== 0 || !session) return
    if (lastScrolledId.current === id) return
    lastScrolledId.current = id
    const el = chatBoxRef.current
    if (el) el.scrollTop = el.scrollHeight
  }, [id, tab, session])

  const pendingApprovals = (session?.approvals || []).filter((a) => a.status === 'pending')
  const pendingMentions = (session?.mentions || []).filter((m) => m.status === 'pending')
  const pendingMention = pendingMentions[0]
  const status = STATUS[session?.status] || { label: session?.status, color: 'default' }

  const approve = async (node, ok) => {
    try {
      await approveSession(id, node, ok)
      refresh()
    } catch (e) { setError(e.message) }
  }

  const adopt = async (adopted) => {
    try {
      await adoptSession(id, adopted)
      refresh()
    } catch (e) { setError(e.message) }
  }

  const restart = async () => {
    if (starting || !window.confirm('归档本轮原文并从头重试？新一轮不继承已确认进度、复盘或补充输入。')) return
    setStarting(true)
    try {
      await retrySession(id, session.progress)
      setText('')
      await refresh()
    } catch (e) { setError(e.message) }
    finally { setStarting(false) }
  }

  const send = async () => {
    if (!session || !text.trim()) return
    try {
      // 只有在「会话还活着 + 有 pending @mention」时才走 reply（去接住阻塞中的
      // ask_user）；否则一律走 guidance——已结束的会话会用它重跑（带上用户给的题解）。
      const live = session.status === 'running' || session.status === 'preparing'
      if (live && pendingMention) await sendReply(id, text.trim())
      else await sendGuidance(id, text.trim(), session.progress)
      setText('')
      refresh()
    } catch (e) { setError(e.message) }
  }

  if (embedded && !id) {
    return (
      <Box sx={{ height: '100%', display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
        <Typography color="text.secondary">← 从左侧选择一道题查看详情</Typography>
      </Box>
    )
  }

  if (!session) {
    return (
      <Box sx={{ p: 2, height: embedded ? '100%' : undefined }}>
        {!embedded && <Button startIcon={<ArrowBackIcon />} onClick={() => navigate('/')}>返回</Button>}
        <Typography sx={{ mt: embedded ? 0 : 2 }} color="text.secondary">
          {error || '加载中…'}
        </Typography>
      </Box>
    )
  }

  if (session.memory_task) return <Suspense fallback="正在加载报告…">
    <ReportDetail key={id} id={id} refresh={refresh} Progress={ProgressPanel} checkpoint={session.progress} />
  </Suspense>

  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 1.5, height: embedded ? '100%' : 'calc(100vh - 112px)', minHeight: embedded ? 0 : 560 }}>
      <Paper sx={{ p: 2 }}>
        <Stack direction="row" spacing={1.5} alignItems="center" flexWrap="wrap" useFlexGap>
          {!embedded && (
            <Tooltip title="返回任务列表">
              <IconButton onClick={() => navigate('/')}><ArrowBackIcon /></IconButton>
            </Tooltip>
          )}
          <Typography variant="h6" sx={{ fontWeight: 600 }}>{session.title}</Typography>
          <Chip size="small" label={session.category} variant="outlined" />
          <Chip size="small" label={status.label} color={status.color} />
          {pendingApprovals.length > 0 && <Chip size="small" color="warning" label={`待审批 ${pendingApprovals.length}`} />}
          {pendingMentions.length > 0 && <Chip size="small" color="info" label={`@你 ${pendingMentions.length}`} />}
          <Box sx={{ flex: 1 }} />
          <Typography variant="body2" color="text.secondary">
            任务 #{session.id} · {session.created_at || '—'} · {session.tool_calls} 次调用 · {session.replies} 条回复
          </Typography>
        </Stack>
        <Typography variant="body1" sx={{ mt: 1, fontFamily: 'Menlo,monospace', color: 'success.main' }}>
          FLAG {session.flag || '—'}
        </Typography>
        {session.progress && <ProgressPanel data={session.progress} />}
        {session.isolated_retry && !session.is_running && session.status !== 'preparing' &&
          <Stack direction="row" alignItems="center" gap={1}>
            <Button size="small" disabled={starting} onClick={restart}>从头重试</Button>
            {!session.progress && <Typography variant="caption">无可信检查点，仅归档旧记录</Typography>}
          </Stack>}
        {session.verification && (
          <Alert severity={session.verification === 'match' ? 'success' : session.verification === 'error' ? 'error' : 'warning'} sx={{ mt: 1.5 }}>
            {session.verification_summary}。仅核对给定向量，未提交 Flag。
          </Alert>
        )}
        {session.review && (
          <Alert severity={REVIEW_VERDICT[session.review.verdict]?.color || 'info'} sx={{ mt: 1.5 }}>
            <Typography variant="subtitle2">
              独立审核（A14）：{REVIEW_VERDICT[session.review.verdict]?.label || session.review.verdict}
            </Typography>
            {(session.review.reasons || []).length > 0 && (
              <ul style={{ margin: '4px 0 0', paddingLeft: 18 }}>
                {session.review.reasons.map((r, i) => <li key={i}>{r}</li>)}
              </ul>
            )}
            {session.review.needs && (
              <Typography variant="body2" sx={{ mt: 0.5 }}>待补充：{session.review.needs}</Typography>
            )}
          </Alert>
        )}
        {session.status === 'needs_human' && session.pending_adoption && (
          <Alert severity="warning" sx={{ mt: 1.5 }}
            action={
              <Stack direction="row" spacing={1}>
                <Button color="success" size="small" variant="contained" onClick={() => adopt(true)}>采用</Button>
                <Button color="error" size="small" variant="outlined" onClick={() => adopt(false)}>驳回</Button>
              </Stack>
            }>
            <Typography variant="subtitle2">审核通过，待真人采用提交</Typography>
            <Typography variant="body2">
              可信候选 flag：{(session.pending_adoption.flags || []).join(' / ') || '（无）'}
            </Typography>
          </Alert>
        )}
        {session.error && !session.is_running && (
          <Alert severity={['error', 'failed'].includes(session.status) ? 'error' : 'warning'} sx={{ mt: 1.5 }}>
            <Typography variant="subtitle2">失败原因</Typography>
            <Typography variant="body2" sx={{ whiteSpace: 'pre-wrap' }}>{session.error}</Typography>
          </Alert>
        )}
        {pendingApprovals.map((a) => (
          <Alert key={a.node} severity="warning" sx={{ mt: 1.5 }}
            action={
              <Stack direction="row" spacing={1}>
                <Button color="success" size="small" variant="contained" onClick={() => approve(a.node, true)}>批准</Button>
                <Button color="error" size="small" variant="outlined" onClick={() => approve(a.node, false)}>驳回</Button>
              </Stack>
            }>
            <Typography variant="subtitle2">{a.role} 请求审批</Typography>
            <Typography variant="body2">{a.task || '（无任务说明）'}</Typography>
          </Alert>
        ))}
        {pendingMentions.map((m) => (
          <Alert key={m.node} severity="info" sx={{ mt: 1.5 }}
            action={<Button size="small" onClick={() => setTab(0)}>去回复</Button>}>
            <Typography variant="subtitle2">{m.from} @ 你</Typography>
            <Typography variant="body2" sx={{ whiteSpace: 'pre-wrap' }}>{m.text}</Typography>
          </Alert>
        ))}
        {error && <Alert severity="error" sx={{ mt: 1.5 }}>{error}</Alert>}
      </Paper>

      <Paper sx={{ flex: 1, display: 'flex', flexDirection: 'column', minHeight: 0 }}>
        <Tabs variant="scrollable" value={tab} onChange={(e, v) => setTab(v)} sx={{ px: 1.5, borderBottom: '1px solid', borderColor: 'divider' }}>
          <Tab label="通话" /><Tab label="题解" /><Tab label="Findings" /><Tab label="流程" /><Tab label="历次复盘" />
        </Tabs>
        <Box ref={chatBoxRef} sx={{
          flex: 1, overflow: 'auto', px: 2.5, py: 2, fontSize: 14, lineHeight: 1.75,
          wordBreak: 'break-word',
          '& h1': { fontSize: 22, mt: 2, mb: 1 },
          '& h2': { fontSize: 18, mt: 2, mb: 1 },
          '& h3': { fontSize: 16, mt: 1.5, mb: 0.75 },
          '& pre': { bgcolor: '#0b0f15', p: 1.5, borderRadius: 1, overflow: 'auto' },
          '& code': { fontFamily: 'Menlo,monospace' },
          '& blockquote': { borderLeft: '3px solid', borderColor: 'primary.main', ml: 0, pl: 1.5, color: 'text.secondary' },
          '& table': { borderCollapse: 'collapse', width: '100%', my: 1 },
          '& th, & td': { border: '1px solid', borderColor: 'divider', px: 1, py: 0.5 },
        }}>
          {tab === 0 && (
            <Stack spacing={1.5}>
              {(session.messages || []).map((m, i) => (
                <MessageBubble key={i} m={m}
                  onReply={(name) => setText(`@${name} `)} />
              ))}
              {pendingMentions.map((m) => (
                <Alert key={m.node} severity="warning">
                  <Typography variant="subtitle2">{m.from} @ 你</Typography>
                  <Typography variant="body2" sx={{ whiteSpace: 'pre-wrap' }}>{m.text}</Typography>
                </Alert>
              ))}
              {!(session.messages || []).length && (
                <Typography color="text.secondary">等待团队开始…</Typography>
              )}
            </Stack>
          )}
          {tab === 1 && (session.writeup ? (
            <ReactMarkdown remarkPlugins={[remarkGfm]}>{session.writeup}</ReactMarkdown>
          ) : <Typography color="text.secondary">（尚未生成题解）</Typography>)}
          {tab === 2 && (
            <Stack spacing={2}>
              <Box>
                <Typography variant="subtitle2" sx={{ mb: 0.5 }}>访问过的路径</Typography>
                <Typography component="pre" sx={{ fontFamily: 'Menlo,monospace', fontSize: 12, whiteSpace: 'pre-wrap', m: 0 }}>
                  {(session.paths || []).map((p) => `- ${p}`).join('\n') || '—'}
                </Typography>
              </Box>
              <Box>
                <Typography variant="subtitle2" sx={{ mb: 0.5 }}>工具使用</Typography>
                <Stack direction="row" spacing={0.5} flexWrap="wrap" useFlexGap>
                  {Object.entries(session.tools_used || {}).map(([name, count]) => (
                    <Chip key={name} size="small" label={`${name} × ${count}`} />
                  ))}
                </Stack>
              </Box>
            </Stack>
          )}
          {tab === 3 && <FlowGraph session={session} />}
          {reviewing && (
            <Stack spacing={1.5}>
              <Typography color="text.secondary" variant="body2">
                复盘仅供查看。重试或继续解题后，上一轮记录会保存在这里。
              </Typography>
              {session.progress?.archives?.map(a => (
                <Typography variant="body2" key={a.run_id}>
                  {new Date(a.archived_ms).toLocaleString()} · {modes[a.mode]} · 原文已归档 {a.events} 条
                </Typography>
              ))}
              {session.reviews?.length === 0 && <Typography>暂无历史轮次</Typography>}
              {session.reviews?.map((run, i) => (
                <Box component="details" key={i} sx={{ borderBottom: 1, borderColor: 'divider', pb: 1 }}>
                  <Box component="summary" sx={{ cursor: 'pointer', fontWeight: 600 }}>
                    第 {i + 1} 轮 · {STATUS[run.status]?.label || run.status} · {run.inputs.length} 条补充
                  </Box>
                  {run.error && <Alert severity="warning" sx={{ whiteSpace: 'pre-wrap' }}>{run.error}</Alert>}
                  {run.inputs.length > 0 && <h3>我的题解与回复</h3>}
                  {run.inputs.map((note, j) => <Box key={j} sx={{ whiteSpace: 'pre-wrap', mb: 1 }}>{note}</Box>)}
                  {run.summaries.length > 0 && <h3>角色总结</h3>}
                  {run.summaries.map((r, j) => (
                    <Box key={j} sx={{ whiteSpace: 'pre-wrap' }}><b>{r.name || r.role}</b> {r.summary}</Box>
                  ))}
                  {run.writeup && !run.inputs.includes(run.writeup) && (
                    <><h3>本轮题解</h3><Box sx={{ whiteSpace: 'pre-wrap' }}>{run.writeup}</Box></>
                  )}
                </Box>
              )).reverse()}
            </Stack>
          )}
        </Box>
        {tab === 0 && (
          <>
            <Divider />
            <Stack direction="row" spacing={1} sx={{ p: 1.5 }}>
              <TextField fullWidth size="small" value={text}
                onChange={(e) => setText(e.target.value)}
                onKeyDown={(e) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); send() } }}
                placeholder={pendingMention
                  ? `回复 @${pendingMention.from}…`
                  : session.is_running
                    ? '给团队发消息（supervisor guidance）…'
                    : session.isolated_retry ? '输入本轮补充说明，旧复盘不进入新请求' : '补充题解 / 提示，带这条信息继续解题（会重跑）…'} />
              <Button variant="contained" endIcon={<SendIcon />} onClick={send}
                disabled={starting || !text.trim()}
                sx={{ whiteSpace: 'nowrap', flexShrink: 0 }}>
                {session.is_running || pendingMention ? '发送' : session.isolated_retry ? '继续执行' : '继续解题'}
              </Button>
            </Stack>
          </>
        )}
      </Paper>
    </Box>
  )
}
