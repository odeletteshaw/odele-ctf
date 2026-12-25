import { useEffect, useRef, useState } from 'react'
import {
  Alert, Button, Checkbox, Chip, Dialog, DialogActions, DialogContent, DialogTitle,
  FormControlLabel, LinearProgress, MenuItem, Pagination, Paper, Stack, Tab, Tabs, TextField, Typography,
} from '@mui/material'
import { memoryApi as api, memoryStatus } from '../api.js'
import MemoryFeedback from './MemoryFeedback.jsx'
import LegacyMemoryPage from './LegacyMemoryPage.jsx'

const kinds = { lesson: '经验', fact: '事实', preference: '偏好', episode: '事件' }
const states = { unverifiable: '来源核验失败', active: '生效', suspended: '暂停', revoked: '已撤销', retired: '已退役', superseded: '已替代' }
const row = { direction: 'row', spacing: 1, alignItems: 'center', flexWrap: 'wrap', useFlexGap: true }
const card = { p: 2, overflowWrap: 'anywhere' }
const pageSize = 20

const defaults = { review_days: 30, valid_days: 90 }
const validWindow = w => Number.isInteger(w.review_days) && Number.isInteger(w.valid_days) &&
  w.review_days > 0 && w.review_days <= w.valid_days && w.valid_days <= 3650

function TermFields({ value, update }) {
  return <Stack {...row}>
    {Object.entries({ review_days: '复核间隔（天）', valid_days: '有效期（天）' }).map(([key, label]) =>
      <TextField key={key} type="number" size="small" sx={{ width: 165 }} label={label}
        inputProps={{ min: 1, max: 3650 }} value={value[key] || ''}
        onChange={e => update({ ...value, [key]: Number(e.target.value) })} />)}
    {!validWindow(value) && <Typography color="error" variant="caption">请填 1 至 3650 的整数，复核不得晚于到期。</Typography>}
  </Stack>
}

function Heading({ item }) {
  const due = item.valid_until_ms && item.valid_until_ms <= Date.now() ? '已过期' :
    item.review_due_ms && item.review_due_ms <= Date.now() ? '待复核' : null
  return <Stack {...row}>
    <Chip size="small" label={kinds[item.kind]} />
    <Typography variant="subtitle1" fontWeight={700} flex={1}>{item.logical_key}</Typography>
    {item.revision_no && <Typography variant="caption">v{item.revision_no}</Typography>}
    {item.state && <Chip size="small" variant="outlined" color={item.state === 'active' ? (due ? 'warning' : 'success') : 'default'}
      label={item.state === 'active' && due ? due : states[item.state]} />}
  </Stack>
}

function DraftDialog({ original, unassigned, close, save, busy }) {
  const [kind, setKind] = useState(original?.kind || 'lesson')
  const [error, setError] = useState('')
  const pref = kind === 'preference'
  function submit(e) {
    e.preventDefault()
    const { logical_key, claim, conditions, source_ref, input_group, legacy_id } = Object.fromEntries(new FormData(e.target))
    const draft = { kind, logical_key, claim }
    if (pref) return save({ ...draft, expected: original?.lock_version || 0 })
    try {
      draft.conditions = JSON.parse(conditions)
      if (!draft.conditions || Array.isArray(draft.conditions) || typeof draft.conditions !== 'object' ||
        Object.values(draft.conditions).some(x => !['boolean', 'string'].includes(typeof x) && !Number.isSafeInteger(x))) throw Error()
    } catch {
      setError('条件请填 JSON 对象，值支持文本、整数或布尔值')
      return
    }
    save({ ...draft, source_ref, input_group, verified: true, legacy_id: legacy_id ? Number(legacy_id) : null })
  }

  return <Dialog open fullWidth onClose={busy ? undefined : close}>
    <form onSubmit={submit}>
      <DialogTitle>{original ? '修正记忆' : '新增记忆'}</DialogTitle>
      <DialogContent>
        <Stack spacing={2} pt={1}>
          {error && <Alert severity="error">{error}</Alert>}
          <TextField select label="类型" value={kind} disabled={!!original} onChange={e => setKind(e.target.value)}>
            {['lesson', 'fact', 'preference'].map(k => <MenuItem key={k} value={k}>{kinds[k]}</MenuItem>)}
          </TextField>
          <TextField required name="logical_key" label="记忆名称" defaultValue={original?.logical_key}
            inputProps={{ readOnly: !!original, maxLength: 256 }} />
          <TextField required name="claim" multiline minRows={2} label="内容" defaultValue={original?.body} />
          {!pref && <>
            <TextField required name="conditions" label="适用条件" defaultValue={original?.conditions_json || '{}'}
              inputProps={{ readOnly: !!original }} helperText="无条件限制时保留 {}" />
            {kind === 'lesson' && !original && unassigned.length > 0 &&
              <TextField select name="legacy_id" label="关联已核对的旧记录（可选）" defaultValue="">
                <MenuItem value="">不关联</MenuItem>
                {unassigned.map(id => <MenuItem key={id} value={id}>旧经验 #{id}</MenuItem>)}
              </TextField>}
            <TextField required name="source_ref" label="证据来源标识" helperText="仅保存摘要，请勿填写密钥或原始材料" />
            <TextField required name="input_group" label="原始输入组" helperText="同一原始材料的不同副本应填写同一组" />
            <FormControlLabel control={<Checkbox required />} label="我已核对来源、适用条件及关联记录，确认内容已脱敏" />
          </>}
        </Stack>
      </DialogContent>
      <DialogActions><Button disabled={busy} onClick={close}>取消</Button>
        <Button type="submit" disabled={busy} variant="contained">{pref ? '保存偏好' : '提交审核'}</Button>
      </DialogActions>
    </form>
  </Dialog>
}

function History({ item, close, edit, busy, change, remove, renew }) {
  const [term, setTerm] = useState(defaults)
  const open = ['active', 'suspended'].includes(item.state)
  return <Dialog open fullWidth onClose={busy ? undefined : close} sx={{ overflowWrap: 'anywhere' }}>
    <DialogTitle>版本与证据</DialogTitle>
    <DialogContent>
      <Stack spacing={2}>
        <Heading item={item} />
        {item.state === 'active' && ['fact','lesson'].includes(item.kind) && <>
          <TermFields value={term} update={setTerm} />
          <Button disabled={busy || !validWindow(term)} onClick={() => {
            if (confirm('已重新核对当前版本的来源及条件，确认从现在重新计算期限？')) renew(term)
          }}>复核并更新期限</Button>
        </>}
        {!!item.legacy_ids.length && <Typography>关联旧经验 #{item.legacy_ids.join('、#')}</Typography>}
        {item.revisions.map(v => <Paper variant="outlined" key={v.revision_id} sx={card}>
          <Typography variant="subtitle2">v{v.revision_no} · {states[v.state]} · {new Date(v.recorded_ms).toLocaleString()}</Typography>
          {v.review_due_ms && <Typography variant="body2">复核 {new Date(v.review_due_ms).toLocaleString()} · 到期 {new Date(v.valid_until_ms).toLocaleString()}</Typography>}
          <Typography sx={{ whiteSpace: 'pre-wrap', my: 1 }}>{v.body ?? '正文已隐藏'}</Typography>
          {v.conditions_json && v.conditions_json !== '{}' && <Typography>适用条件 {v.conditions_json}</Typography>}
          <Typography variant="caption" color="text.secondary">版本 ID {v.revision_id}</Typography>
          {!v.evidence.length && <Typography variant="body2">无关联证据</Typography>}
          {v.evidence.map(e => <Stack key={e.source_object_id} mt={1}>
            <Typography variant="body2">{e.stance === 'support' ? '支持' : '反驳'} · {e.origin === 'product' ? '宿主核对的任务产物' : '人工声明'}
              {' · '}{states[e.state] || e.state} · {e.reviewer} {e.verified_ms && new Date(e.verified_ms).toLocaleString()}</Typography>
            {e.run_id && <Typography variant="caption">来源运行 {e.run_id}</Typography>}
            <Typography variant="caption">证据 ID {e.source_object_id}</Typography>
            {e.source_digest && <Typography variant="caption">来源摘要 {e.source_digest}<br />输入组摘要 {e.group_digest}</Typography>}
          </Stack>)}
        </Paper>)}
      </Stack>
    </DialogContent>
    <DialogActions sx={{ flexWrap: 'wrap' }}>
      <Button disabled={busy} color="error" onClick={remove}>删除</Button>
      {open && <Button disabled={busy} color="warning" onClick={() => change('revoke')}>撤销</Button>}
      {item.state === 'suspended' && <Button disabled={busy} onClick={() => change('recheck')}>复核恢复</Button>}
      {open && item.kind !== 'episode' && <Button disabled={busy} onClick={edit}>修正</Button>}
      <Button disabled={busy} onClick={close}>关闭</Button>
    </DialogActions>
  </Dialog>
}

function Candidate({ entry, decide, busy, supplement }) {
  const [term, setTerm] = useState(defaults)
  const [adding, setAdding] = useState(false)
  const { proposal: p, target, legacy_ids, dispute } = entry
  const refuted = dispute?.refuted.includes(entry.candidate_id)
  const correct = target && target.body !== p.claim
  return <Paper sx={card}>
    <Stack spacing={1}>
      <Heading item={p} />
      {target && <Alert severity="info">原版本 v{target.revision_no} · {states[target.state]}　{target.body || '正文已隐藏'}</Alert>}
      <Typography sx={{ whiteSpace: 'pre-wrap' }}>{p.claim}</Typography>
      <Typography variant="body2">适用条件 {p.conditions_json} {legacy_ids.length ? ' · 旧经验 #' + legacy_ids.join('、#') : ''}</Typography>
      <Typography variant="caption">按原始输入去重的支持组 {entry.independent_groups}（人工声明按所填组计数） · 反证 {p.counter_refs.length}</Typography>
      {refuted && <Alert severity="error">这项主张有已核验的反例，不能批准。同值候选也受此限制。</Alert>}
      {p.counter_refs.map(id => <Typography key={id} variant="caption">反例引用 · {id}</Typography>)}
      {entry.origins.map(e => <Typography key={e.id} variant="caption">
        {e.kind === 'product' ? '宿主核对的任务产物 · 运行 ' + e.run_id : '人工声明'} · {states[e.state] || e.state} · {e.id}
      </Typography>)}
      {(!target || correct) ? <TermFields value={term} update={setTerm} /> :
        <Typography variant="caption">合并证据保留原有期限。</Typography>}
      {adding && <Stack component="form" spacing={1.5} onSubmit={e => {
        e.preventDefault()
        supplement({ ...Object.fromEntries(new FormData(e.currentTarget)), verified: true })
      }}>
        <TextField select name="stance" label="证据立场" defaultValue="support">
          <MenuItem value="support">支持这项主张</MenuItem>
          <MenuItem value="refute">反驳这项主张</MenuItem>
        </TextField>
        <TextField required name="source_ref" label="已核对的来源标识（仅保存摘要）" />
        <TextField required name="input_group" label="原始输入组，同一来源请沿用原组" />
        <FormControlLabel control={<Checkbox required />} label="我已核对本条主张和适用条件，来源信息已脱敏" />
        <Button disabled={busy} type="submit">提交人工补证</Button>
      </Stack>}
      <Stack {...row} justifyContent="flex-end">
        <Button disabled={busy} onClick={() => setAdding(!adding)}>{adding ? '取消补证' : '补充证据'}</Button>
        {!dispute && <Button color="error" disabled={busy} onClick={() => decide('reject')}>驳回</Button>}
        <Button variant="contained" disabled={busy || adding || refuted || (target && !correct && target.state !== 'active') || entry.origins.some(e => e.state !== 'active') || ((!target || correct) && !validWindow(term)) || !p.source_refs.length || !!p.counter_refs.length || (target && !target.body)}
          onClick={() => decide(correct ? 'correct' : 'approve', term)}>{dispute ? '联合裁决并采用此项' : correct ? '确认修正' : target ? '合并证据' : '批准'}</Button>
      </Stack>
    </Stack>
  </Paper>
}

export default function MemoryPage() {
  const [status, setStatus] = useState(null)
  const [list, setList] = useState({ items: [], total: 0 })
  const [candidates, setCandidates] = useState([])
  const [tab, setTab] = useState(0)
  const [filter, setFilter] = useState({ q: '', state: '', kind: '' })
  const [page, setPage] = useState(1)
  const [dialog, setDialog] = useState(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [refresh, setRefresh] = useState(0)
  const pending = useRef(false)
  const reload = () => setRefresh(n => n + 1)
  const close = () => setDialog(null)

  useEffect(() => {
    let cancelled = false
    async function load() {
      const info = await memoryStatus()
      if (cancelled) return
      setStatus(info)
      if (!['p1', 'recovery'].includes(info.mode)) return
      const query = new URLSearchParams({ ...filter, offset: (page - 1) * pageSize, limit: pageSize })
      const [result, queue] = await Promise.all([api('items?' + query), api('candidates')])
      if (cancelled) return
      setList(result)
      setCandidates(queue.candidates)
      if (!result.items.length && page > 1) setPage(1)
    }
    load().catch(e => {
      if (!cancelled) {
        setStatus(null)
        setDialog(null)
        setError(e.message)
      }
    })
    return () => { cancelled = true }
  }, [filter, page, refresh])

  async function run(action, write = true) {
    if (pending.current) return
    pending.current = true
    setBusy(true)
    setError('')
    try {
      const result = await action()
      if (write && result !== false) close()
    } catch (e) {
      close()
      setError(e.message)
    } finally {
      if (write) {
        setList({ items: [], total: 0 })
        setCandidates([])
        reload()
      }
      pending.current = false
      setBusy(false)
    }
  }

  const inspect = id => run(async () => setDialog({ type: 'history', item: await api('items/' + id) }), false)
  const item = dialog?.item
  const path = 'items/' + item?.item_id
  const cleanup = job => api('jobs/' + job + '/cleanup', {})
  function change(action) {
    if (confirm(action === 'revoke' ? '撤销后将停止使用这条记忆，并暂停相关依赖。确定撤销？' : '已重新核对证据并确认可以恢复？'))
      run(() => api(path + '/' + action, { expected: item.lock_version }))
  }
  function remove() {
    run(async () => {
      const impact = await api(path + '/impact')
      if (impact.lock_version !== item.lock_version) throw Error('记忆已更新，请重新查看')
      if (!confirm('将清理 ' + impact.versions + ' 个版本和 ' + impact.legacy_ids.length +
        ' 条关联旧记录，影响 ' + impact.dependent_count + ' 个依赖对象。删除不可撤销，确定继续？')) return false
      const { job_id } = await api(path, { expected: item.lock_version }, 'DELETE')
      await cleanup(job_id)
    })
  }
  function decide(c, decision, term) {
    const data = { ...term, decision, expected: c.lock_version }
    if (c.dispute) {
      const message = decision === 'reject'
        ? '驳回整组待审候选？已暂停的原版本仍需单独复核。'
        : '采用所选主张并驳回组内其他取值？同值候选保留待核验证据。'
      if (!confirm(message)) return
      data.joint = c.dispute.snapshot
    }
    if (decision !== 'reject' && c.target) Object.assign(data, { target: c.target.item_id, version: c.target.lock_version })
    run(() => api('candidates/' + c.candidate_id + '/decisions', data))
  }
  const groups = new Map()
  for (const c of candidates) {
    const key = c.dispute?.snapshot || c.candidate_id
    if (!groups.has(key)) groups.set(key, [])
    groups.get(key).push(c)
  }
  const update = k => e => { setPage(1); setFilter({ ...filter, [k]: e.target.value }) }
  if (!status) return error
    ? <Alert severity="error" action={<Button onClick={() => { setError(''); reload() }}>重试</Button>}>记忆服务加载失败 · {error}</Alert>
    : <LinearProgress />
  if (status.mode === 'legacy') return <LegacyMemoryPage initial={status.lessons} />
  if (status?.mode === 'off') return <Alert severity="warning">记忆管理已关闭，请核对数据库迁移版本和启动模式。</Alert>
  return <Stack spacing={2}>
    {status?.mode === 'recovery' && <Alert severity="warning">恢复模式已暂停记忆召回和自动提炼。仍可审核、撤销及清理记忆。</Alert>}
    {error && <Alert severity="error" onClose={() => setError('')}>{error}</Alert>}
    <Stack {...row}>
      <Typography variant="h6" fontWeight={700}>记忆管理</Typography>
      {status && <Chip size="small" label={'P1 · ' + status.project} />}
      <Button sx={{ ml: 'auto' }} disabled={busy} onClick={() => { setError(''); reload() }}>刷新</Button>
      <Button variant="contained" disabled={busy || !status} onClick={() => setDialog({ type: 'draft' })}>新增记忆</Button>
    </Stack>
    {(busy || (!status && !error)) && <LinearProgress />}
    {status?.jobs.map(job => <Alert severity="warning" key={job} action={<Button disabled={busy}
      onClick={() => run(() => cleanup(job))}>继续清理</Button>}>记忆已停用，删除作业 {job} 尚未完成</Alert>)}
    <Tabs value={tab} onChange={(_, n) => setTab(n)}>
      <Tab label={'记忆库 · ' + list.total} /><Tab label={'待审核 · ' + candidates.length} />
      <Tab label="反馈记录" />
    </Tabs>
    {tab === 2 ? <MemoryFeedback {...{ refresh, busy, run, inspect }} /> : tab === 0 ? <>
      <Stack {...row}>
        <TextField size="small" label="搜索名称或内容" value={filter.q} onChange={update('q')} sx={{ flex: 1, minWidth: 180 }} />
        {[['kind', '类型', kinds], ['state', '状态', states]].map(([k, name, options]) =>
          <TextField key={k} select size="small" label={name} value={filter[k]} onChange={update(k)} sx={{ minWidth: 110 }}>
            <MenuItem value="">全部</MenuItem>
            {Object.entries(options).filter(([v]) => v !== 'superseded').map(([v, label]) => <MenuItem key={v} value={v}>{label}</MenuItem>)}
          </TextField>)}
      </Stack>
      {list.items.map(i => <Paper key={i.item_id} sx={card}>
        <Heading item={i} />
        <Typography sx={{ my: 1, whiteSpace: 'pre-wrap' }}>{i.body ?? '正文已隐藏'}</Typography>
        <Stack {...row} justifyContent="space-between">
          <Typography variant="caption" color="text.secondary">{new Date(i.recorded_ms).toLocaleString()}</Typography>
          <Button disabled={busy} onClick={() => inspect(i.item_id)}>版本与证据</Button>
        </Stack>
      </Paper>)}
      {!list.total && status && <Alert severity="info">未找到记忆。新经验和事实需审核通过后才会出现。</Alert>}
      {list.total > pageSize && <Pagination page={page} count={Math.ceil(list.total / pageSize)} onChange={(_, n) => setPage(n)} />}
    </> : <>
      {!!status.quarantined?.memories && <Alert severity="info">{status.quarantined.memories} 条历史记忆已保留在隔离区，未自动启用。</Alert>}
      {!!status?.unassigned.length && <Alert severity="info">有 {status.unassigned.length} 条旧经验仍在隔离。核对原始资料后，可在新增经验时关联旧记录编号。</Alert>}
      {[...groups].map(([key, entries]) => <Stack spacing={1} key={key}>
        {entries[0].dispute && <Alert severity="warning" action={
          <Button disabled={busy} color="inherit" onClick={() => decide(entries[0], 'reject')}>整组驳回</Button>
        }>
          联合审核 · {entries.length} 条待审候选。请核对同一条件下的所有取值、原版本与反例。
          如需保留已暂停的原版本，请先整组驳回，再到记忆库复核原版本。
        </Alert>}
        {entries.map(c => <Candidate key={c.candidate_id + ':' + c.lock_version} entry={c} busy={busy}
          supplement={data => run(() => api('candidates/' + c.candidate_id + '/evidence', { ...data, expected: c.lock_version }))}
          decide={(action, term) => decide(c, action, term)} />)}
      </Stack>)}
      {!candidates.length && <Typography color="text.secondary">暂无待审核候选</Typography>}
    </>}
    {dialog?.type === 'history' && <History {...{ item, close, busy, change, remove }}
      renew={term => run(() => api(path + '/renew', { ...term, expected: item.lock_version, verified: true }))} edit={() => setDialog({ type: 'draft', item })} />}
    {dialog?.type === 'draft' && <DraftDialog original={item} unassigned={status.unassigned} close={close} busy={busy}
      save={data => run(async () => { await api('items', data); setTab(data.kind === 'preference' ? 0 : 1) })} />}
  </Stack>
}
