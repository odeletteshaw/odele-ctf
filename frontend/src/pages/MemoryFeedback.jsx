import { useEffect, useState } from 'react'
import { Alert, Button, Chip, LinearProgress, Pagination, Paper, Stack, Tab, Tabs, Typography } from '@mui/material'
import { memoryApi } from '../api.js'

const labels = { helpful: '有帮助', irrelevant: '本次无关', incorrect: '内容有误', missing: '缺少记忆', verified: '已核验' }
const stages = { validated: '校验通过', sent: '已发送' }
const targets = { run: '任务', request: '请求', read: '版本' }
const size = 15
const usd = nano => nano == null ? '金额未知' : (nano / 1e9).toFixed(9) + ' USD'
const outcomes = { pending: '未确认返回', returned: '已返回', failed: '未通过', discarded: '结果已隔离' }
const checks = { matched: '用量一致', unknown: '待确认', missing: '缺少用量', duplicate: '重复回执', mismatch: '对账不符' }
const status = { confirmed: '产物已确认', review: '产物待复核', unconfirmed: '产物未确认', running: '运行中', completed: '完成', interrupted: '中断', failed: '失败', cancelled: '取消' }

export default function MemoryFeedback({ refresh, busy, run, inspect }) {
  const [view, setView] = useState('calls')
  const [page, setPage] = useState(1)
  const [data, setData] = useState(null)
  const [error, setError] = useState('')
  useEffect(() => {
    let current = true
    setData(null)
    setError('')
    memoryApi('feedback?limit=' + size + '&offset=' + (page - 1) * size)
      .then(result => {
        if (!current) return
        if (!result[view].length && page > 1) setPage(1)
        else setData(result)
      }).catch(e => { if (current) setError(e.message) })
    return () => { current = false }
  }, [page, refresh, view])
  if (error) return <Alert severity="error">{error}</Alert>
  if (!data) return <LinearProgress />
  const totals = data.call_totals
  const count = view === 'calls' ? totals.retained : view === 'billing' ? totals.total : data.total
  function rateCall(c, target, kind) {
    run(() => memoryApi('feedback', { run_id: c.run_id, target_kind: target,
      target_id: target === 'request' ? c.request_id : c.run_id, kind }))
  }
  function rate(read, kind) {
    if (kind === 'incorrect' && !confirm('如果该版本仍在生效，将暂停它及相关依赖，等待复核。确定提交？')) return
    run(() => memoryApi('feedback', { run_id: read.run_id, target_kind: 'read', target_id: read.read_id, kind }))
  }
  return <Stack spacing={1.5}>
    <Tabs value={view} onChange={(_, v) => { setPage(1); setView(v); setData(null) }}>
      <Tab value="calls" label="调用与用量" /><Tab value="billing" label="计量账本" /><Tab value="reads" label="版本反馈" />
    </Tabs>
    {view !== 'reads' && totals.total > 0 && <>
      <Alert severity={totals.cost_nano_usd == null ? 'warning' : 'success'}>
        项目累计 {totals.total} 笔 · 已删除会话 {totals.erased} 笔 · 账单已核对 {totals.statement_matched} 笔 · 待核对 {totals.unsettled} 笔（含未确认返回 {totals.pending} 笔）
      </Alert>
      <Typography>账单总量　{totals.statement_tokens == null ? '用量未核齐' : totals.statement_tokens + ' Token'} · 总费用　{usd(totals.cost_nano_usd)}</Typography>
      <Typography variant="body2">已核对 {totals.known_tokens} Token · 已提供金额 {totals.priced} 笔{totals.priced > 0 && '，小计 ' + usd(totals.known_nano_usd)}</Typography>
    </>}
    {view === 'billing' ? <>
      <Typography color="text.secondary">删除会话后仍保留计量记录。补到账单只更新计量状态，不改变原始调用结果。</Typography>
      {!data.billing.length && <Typography>暂无计量记录</Typography>}
      {data.billing.map(b => <Paper key={b.charge_id} sx={{ p: 2, overflowWrap: 'anywhere' }}>
        <Typography>{new Date(b.started_ms).toLocaleString()} · {b.erased_ms ? '会话已删除' : '会话保留'} · {b.statement_digest ? '账单已核对' : '待核对'}</Typography>
        <Typography variant="body2">原始回执 {checks[b.reconciliation]} · 输入 {b.input_tokens ?? '—'} · 输出 {b.output_tokens ?? '—'} · {usd(b.nano_usd)}</Typography>
        <Typography variant="caption">计量 ID {b.charge_id} · 回执摘要 {b.receipt || '—'}</Typography>
      </Paper>)}
    </> : view === 'calls' ? <>
      {totals.total > 0 && <>
        <Typography variant="body2">累计回执用量一致 {totals.matched} · 缺少用量 {totals.missing} · 异常 {totals.conflicts} · 结果隔离 {totals.discarded}</Typography>
        <Typography variant="body2">回执用量小计（Token）　输入 {totals.input_tokens} · 输出 {totals.output_tokens} · 合计 {totals.total_tokens} · 记忆增加的输入 {totals.added_tokens}</Typography>
      </>}
      {!data.calls.length && <Typography color="text.secondary">暂无保留的会话调用明细</Typography>}
      {data.calls.map(c => <Paper key={c.request_id} sx={{ p: 2, overflowWrap: 'anywhere' }}>
        <Stack spacing={1}>
          <Typography variant="subtitle1">会话 #{c.session_id} · {c.node_id} · {c.model || '等待回执'} · {checks[c.reconciliation]} · {c.statement_digest ? "账单已核对" : "账单未核实"}</Typography>
          <Typography variant="body2">调用 {outcomes[c.outcome]} · 节点{status[c.node_status]} · 任务{status[c.run_status]} · {status[c.result_status]} · 召回 {c.candidates.length} / 入选 {c.selected.length} / 确认发送 {c.sent.length}</Typography>
          <Typography variant="body2">输入 {c.input_tokens ?? '—'} · 输出 {c.output_tokens ?? '—'} · 合计 {c.total_tokens ?? '—'} · 记忆块计数 {c.block_tokens}</Typography>
          <Typography variant="caption">请求 {c.request_id}　运行 {c.run_id}　计量 ID {c.charge_id}</Typography>
          <details><summary>查看版本与回执</summary>
            <Typography variant="body2">回执摘要 {c.receipt || '—'} · 召回 {c.candidates.join('、') || '无'} · 入选 {c.selected.join('、') || '无'}</Typography>
            {c.sent.map(x => <Typography key={x.read_id} variant="body2">已发送 {x.revision_id} · 块内分摊 {x.token_cost} · {labels[x.rating] || '未评价'}</Typography>)}
          </details>
          <Stack direction="row" flexWrap="wrap" useFlexGap gap={1}>
            <Button disabled={busy || c.rating === 'missing'} onClick={() => rateCall(c, 'request', 'missing')}>本次缺少记忆</Button>
            {['helpful', 'irrelevant'].map(k => <Button key={k} disabled={busy || c.rating === k || c.outcome !== 'returned'}
              onClick={() => rateCall(c, 'request', k)}>本次{labels[k]}</Button>)}
            <Button disabled={busy || c.run_status === 'running' || c.run_rating === 'verified'}
              onClick={() => rateCall(c, 'run', 'verified')}>任务结果已核验</Button>
          </Stack>
          <Typography variant="caption">请求评价 {labels[c.rating] || '无'} · 任务评价 {labels[c.run_rating] || '无'}</Typography>
        </Stack>
      </Paper>)}
    </> : <>
    <Alert severity="info">校验记录不代表模型收到了记忆。新调用只对确认发送的版本单独评分，任务和请求评价不会分摊给各版本。</Alert>
    {Object.entries(data.coverage).map(([stage, s]) => <Typography key={stage}>
      {stages[stage] || stage} · {s.total} 条　已评价 {s.rated} 条　待评价 {s.unrated} 条　覆盖率 {(s.coverage * 100).toFixed(1)}%
    </Typography>)}
    <Stack direction="row" flexWrap="wrap" useFlexGap gap={1}>
      {data.signals.map(s => <Chip key={[s.actor_type, s.target_kind, s.kind].join('/')} size="small"
        label={[(s.actor_type === 'owner' ? '用户' : 'Agent'), targets[s.target_kind], labels[s.kind], s.n].join(' · ')} />)}
    </Stack>
    {!data.total && <Typography color="text.secondary">暂无可评价的读取记录</Typography>}
    {data.reads.map(r => <Paper key={r.read_id} sx={{ p: 2, overflowWrap: 'anywhere' }}>
      <Typography variant="subtitle1">{r.logical_key} · v{r.revision_no} · {stages[r.stage] || r.stage}</Typography>
      <Typography variant="caption">请求 {r.request_id}　{r.rating && '最近评价 ' + labels[r.rating]}</Typography>
      <Stack direction="row" flexWrap="wrap" gap={1}>
        <Button disabled={busy} onClick={() => inspect(r.item_id)}>版本与证据</Button>
        {r.can_rate && ['helpful', 'irrelevant', 'incorrect'].map(k => <Button key={k} disabled={busy || r.rating === k}
          color={k === 'incorrect' ? 'warning' : 'primary'} onClick={() => rate(r, k)}>{labels[k]}</Button>)}
      </Stack>
    </Paper>)}
    </>}
    {count > size && <Pagination count={Math.ceil(count / size)} page={page} onChange={(_, n) => setPage(n)} />}
  </Stack>
}
