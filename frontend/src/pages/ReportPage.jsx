import { useCallback, useEffect, useRef, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import {
  Alert, Box, Button, Chip, Dialog, DialogContent, DialogTitle, FormControlLabel,
  LinearProgress, MenuItem, Paper, Stack, Switch, TextField, Typography,
} from '@mui/material'
import api, { memoryApi, stopSession } from '../api.js'

const url = '/api/report-tasks'
const periods = { daily: '每日', weekly: '每周', monthly: '每月', quarterly: '每季度', yearly: '每年' }
const stages = { running: '运行中', completed: '已完成', interrupted: '已中断', pending: '待执行', started: '执行中', confirmed: '已确认', review: '待核对' }
const modes = { new: '首次运行', resume: '继续执行', retry: '从头重试' }
const row = { direction: 'row', spacing: 1, useFlexGap: true, flexWrap: 'wrap', alignItems: 'center' }
const card = { p: 2, overflowWrap: 'anywhere' }
const memoryLabel = '使用长期记忆（查询及生成待审候选）'

function submit(path, body) {
  const opts = { method: 'POST', body: JSON.stringify({ ...body, operation_id: crypto.randomUUID() }) }
  return api(path, opts).catch(e => {
    if (e instanceof TypeError) return api(path, opts)
    throw e
  })
}

function useReports(path, delay) {
  const [data, setData] = useState(null)
  const [error, setError] = useState('')
  const serial = useRef(0)
  const load = useCallback(async () => {
    const seq = ++serial.current
    try {
      const result = await api(path)
      if (seq === serial.current) { setData(result); setError('') }
    } catch (e) {
      if (seq === serial.current) { setData(null); setError(e.message) }
    }
  }, [path])
  useEffect(() => {
    load()
    const timer = setInterval(load, delay)
    return () => { clearInterval(timer); serial.current++ }
  }, [delay, load])
  return { data, error, load }
}

function Governance({ data:g, reload }) {
  const [message, setMessage] = useState('')
  const [waiting, setWaiting] = useState(false)
  if (!g) return null
  const blocked = g.paused || g.stopped || g.pending > 0
  async function toggle() {
    setWaiting(true)
    try {
      await api(url+'/control/pause?paused='+!g.paused, {method:'POST'})
      setMessage('')
    } catch(e) { setMessage(e.message) }
    finally { await reload(); setWaiting(false) }
  }
  return <Paper sx={card}><Stack spacing={1}>
    <Stack {...row}>
      <Typography variant="h6">模拟发送与对账</Typography>
      <Chip color={blocked ? 'warning' : 'success'} label={g.stopped || (g.pending ? '费用待核对' : g.paused ? '已暂停' : '允许模拟发送')} />
      {g.interactive && !g.stopped && <Button variant="outlined" disabled={waiting} onClick={toggle}>{g.paused ? '恢复模拟发送' : '暂停模拟发送'}</Button>}
    </Stack>
    <Typography>已对账 {g.matched} 次 · 预留及已用 {g.calls}/{g.max_calls} 次 · {g.tokens}/{g.max_tokens} Token</Typography>
    <LinearProgress variant="determinate" value={Math.min(100,100*g.nano/g.max_nano)} />
    <Typography variant="body2">模拟费用 ${(g.nano/1e9).toFixed(6)} / ${(g.max_nano/1e9).toFixed(2)} · 实际费用 $0</Typography>
    <Typography variant="caption">本机临时库 · 服务退出后清空。暂停后可提交任务验证拒发，已发送的调用仍会对账。</Typography>
    {message && <Alert severity="error">{message}</Alert>}
  </Stack></Paper>
}

export default function ReportPage() {
  const navigate = useNavigate()
  const [team, setTeam] = useState(false)
  const [memory, setMemory] = useState(false)
  const [text, setText] = useState('1 weekly\n2 weekly')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const list = useReports(url, busy ? 750 : 4000)
  async function create() {
    setError('')
    setBusy(true)
    try {
      const reports = text.trim().split(/\n+/).map(line => {
        const [code, frequency, ...extra] = line.trim().split(/\s+/)
        if (!/^[1-9]\d{0,5}$/.test(code) || extra.length || (frequency && !Object.hasOwn(periods, frequency)))
          throw Error('每行填写 1 到 999999 的编号，可在空格后填写周期英文代码。')
        return { number: Number(code), frequency: frequency || null }
      })
      if (reports.length > 48 || new Set(reports.map(r => r.number)).size !== reports.length)
        throw Error('最多 48 份，报告编号不能重复。')
      const task = await submit(url, { source: { reports, team, memory } })
      navigate('/sessions/' + task.id)
    } catch (e) { setError(e.message); list.load() }
    finally { setBusy(false) }
  }
  return <Stack spacing={2} maxWidth={900} mx="auto" pb={5}>
    <Stack {...row}><Typography variant="h5">报告周期核对</Typography><Chip label="本地模拟 · 无工具" /></Stack>
    {list.error && <Alert severity="error">{list.error}</Alert>}
    {!list.data && !list.error && <LinearProgress />}
    {list.data && !list.data.enabled && <Alert severity="info">当前未启用报告任务。需使用 P1 数据库，并在后端配置 ODELE_REPORT_TASKS=mock。不会自动切换数据库或请求外部模型。</Alert>}
    <Governance data={list.data?.governance} reload={list.load} />
    {list.data?.enabled && <>
      <Paper sx={card}><Stack spacing={1.5}>
        <Typography>模板 2 · 每行一份报告。输入编号和周期，或仅输入编号查询已审核的项目周期。</Typography>
        <Typography variant="body2" color="text.secondary">{Object.entries(periods).map(([k,v]) => v + ' ' + k).join('　')}</Typography>
        <TextField multiline minRows={3} maxRows={10} label="报告编号和周期" value={text} disabled={busy} onChange={e => setText(e.target.value)} />
        <Stack {...row}>
          <Button disabled={busy} onClick={() => setText(Array.from({length:12}, (_,i) => (i+1)+' weekly').join('\n'))}>填入 12 份示例</Button>
          <Button disabled={busy} onClick={() => setText('1\n2')}>仅查询示例</Button>
        </Stack>
        <FormControlLabel control={<Switch disabled={busy} checked={team} onChange={e => setTeam(e.target.checked)} />} label={team ? '多 Agent · 每批最多 4 份' : '单 Agent · 每批 1 份'} />
        <FormControlLabel control={<Switch disabled={busy} checked={memory} onChange={e => setMemory(e.target.checked)} />} label={memoryLabel} />
        <Typography variant="body2" color="text.secondary">编号与周期随会话保存，供检查点恢复。{memory ? '明确填写的周期会生成待审候选，未填写时只查询。' : '不查询或形成长期记忆，仍保存进度与调用记录。'}</Typography>
        {error && <Alert severity="error">{error}</Alert>}
        <Button variant="contained" disabled={busy} onClick={create}>{busy ? '核对中，可在下方打开运行进度' : '新建并核对'}</Button>
      </Stack></Paper>
      <Typography variant="h6">报告任务</Typography>
      {list.data.tasks.map(t => <Paper sx={card} key={t.id}><Stack {...row}>
        <Button component={Link} to={'/sessions/' + t.id}>查看任务 #{t.id}</Button>
        <Chip size="small" label={stages[t.status] || t.status} />
        <Typography variant="caption">运行 {t.run_id}</Typography>
        {t.status==='running' && <Button color="warning" onClick={() => stopSession(t.id).then(list.load).catch(e=>setError(e.message))}>停止</Button>}
      </Stack></Paper>)}
    </>}
  </Stack>
}

export function ReportDetail({ id, refresh, Progress, checkpoint }) {
  const path = url + '/' + id
  const { data, error, load } = useReports(path, 2500)
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState(null)
  const [override, setOverride] = useState(null)
  const [detail, setDetail] = useState(null)
  async function act(fn, success) {
    setBusy(true); setNotice(null); setDetail(null)
    try {
      await fn()
      setNotice({ severity: 'success', text: success })
    } catch (e) { setNotice({ severity: 'error', text: e.message }) }
    finally { await load(); refresh(); setBusy(false) }
  }
  const back = <Button component={Link} to="/reports">全部报告任务</Button>
  if (!data) return <Stack spacing={2} sx={{ overflowY:'auto' }}>
    {back}
    {error ? <Alert severity="warning">无法加载报告输入。{error}</Alert> : <LinearProgress />}
    {checkpoint && <Progress data={checkpoint} />}
  </Stack>
  const { source, progress: cp, calls } = data
  const retryMemory = override ?? source.memory
  const review = cp.steps.filter(s => s.status === 'review').map(s => s.key)
  function restart(action) {
    const resume = action==='resume'
    const question = resume ? (review.length ? '已核对以下步骤并允许重做？'+review.join('、') : '复用已确认进度并继续？') :
      '保留历史，从第一份开始重新核对？本次长期记忆将' + (retryMemory ? '开启。' : '关闭。')
    if (!window.confirm(question)) return
    const params = resume ? {reset:review} : {memory:retryMemory}
    act(() => submit(path,{action,run_id:cp.run_id,version:cp.version,...params}), '本轮已提交，请查看最新进度。')
  }
  const rate = (run_id, target_kind, target_id, kind) => act(() =>
    memoryApi('feedback',{run_id,target_kind,target_id,kind}), '已记录反馈 · ' + target_id)
  function inspect(r) {
    act(async () => {
      const info = await memoryApi('items/'+r.item_id)
      const v = info.revisions.find(x => x.revision_id===r.revision_id)
      if (!v || v.state!=='active') throw Error('引用已失效，请查看最新状态。')
      setDetail(v)
    }, '已核对引用版本。')
  }
  const sent = calls.flatMap(c => c.reads)
  const open = detail && sent.some(r=>r.current && r.revision_id===detail.revision_id)
  return <Stack spacing={2} sx={{ overflowY:'auto', height:'100%', pb:4 }}>
    <Stack {...row}>{back}<Button component={Link} to="/memory">记忆库与候选审核</Button><Chip label="本地模拟" /></Stack>
    <Paper sx={card}>
      <Stack {...row}><Typography variant="h6">报告核对 #{id}</Typography><Chip label={stages[cp.status] || cp.status} />
        <Chip label={source.team ? '多 Agent' : '单 Agent'} /><Chip label={'长期记忆'+(source.memory?'开启':'关闭')} /></Stack>
      <Progress data={cp} />
      {cp.status==='running' ? <Button color="warning" onClick={() => act(()=>stopSession(id),'已请求停止。')}>停止运行</Button> :
        <Stack {...row}>
          {cp.status==='interrupted' && <Button variant="contained" disabled={busy} onClick={()=>restart('resume')}>核对并继续执行</Button>}
          <Button disabled={busy} onClick={()=>restart('retry')}>从头重试</Button>
          <FormControlLabel control={<Switch checked={retryMemory} onChange={e=>setOverride(e.target.checked)} />} label="从头重试时使用长期记忆" />
          {cp.status==='completed' && <Button disabled={busy} onClick={()=>rate(cp.run_id,'run',cp.run_id,'verified')}>本轮已核验</Button>}
        </Stack>}
      <Typography variant="caption">继续执行沿用本轮设置。重试不继承进度。已撤销或失效的引用不再展示内容。</Typography>
    </Paper>
    {notice && <Alert severity={notice.severity}>{notice.text}</Alert>}
    {cp.steps.map((step,i)=>{
      const origin = source.reports[i]
      const call = calls.find(c=>c.node_id===step.key)
      const result = step.status==='confirmed' && call?.valid && (origin.frequency || call.reads[0]?.frequency)
      return <Paper key={step.key} sx={card}><Stack spacing={1}>
        <Stack {...row}>
          <Typography fontWeight={600}>报告 {origin.number}</Typography>
          <Chip size="small" label={stages[step.status]} />
          <Typography>{periods[result] || (step.status==='confirmed' ? '未取得可用周期' : '等待确认')}</Typography>
        </Stack>
        <Typography variant="body2">来源 · 模板 2 / {origin.frequency ? '用户原始输入 · '+periods[origin.frequency] : '未提供周期'} </Typography>
        {call && <>
          <Typography variant="caption">{call.inherited ? '复用原运行' : '本轮'} {call.run_id} · 请求 {call.request_id} · {call.total_tokens ?? '待核对'} 模拟 Token
            {call.settled ? ' · 已对账 $'+(call.nano_usd/1e9).toFixed(6) : ' · 待对账'}</Typography>
          {call.reads.map(r=><Stack {...row} key={r.read_id}>
            <Chip label={'项目周期 v'+r.revision_no+' · '+r.state} />
            {r.current && call.valid && <Button disabled={busy} onClick={()=>inspect(r)}>查看版本与来源</Button>}
            {r.current && <Button color="error" disabled={busy} onClick={()=>{
              if (confirm('撤销此版本并使依赖它的任务结果失效？')) act(()=>memoryApi('items/'+r.item_id+'/revoke',{expected:r.lock_version}), '记忆已撤销。')
            }}>撤销记忆</Button>}
            {r.current && ['helpful','irrelevant','incorrect'].map((k,j)=><Button key={k} disabled={busy} onClick={()=>{
              if (k!=='incorrect' || confirm('标记错误会暂停这条记忆。继续？')) rate(call.run_id,'read',r.read_id,k)
            }}>{['记忆有帮助','本次无关','内容有误'][j]}</Button>)}
          </Stack>)}
          {call.valid && <Stack {...row}>
            <Button disabled={busy} onClick={()=>rate(call.run_id,'request',call.request_id,'helpful')}>本次回复有帮助</Button>
            <Button disabled={busy} onClick={()=>rate(call.run_id,'request',call.request_id,'missing')}>本次缺少信息</Button>
          </Stack>}
        </>}
      </Stack></Paper>
    })}
    <Box component="details"><summary>运行历史 · {data.history.length} 轮</summary>
      {data.history.map(h=><Typography variant="body2" key={h.run_id}>{modes[h.mode]} · {stages[h.status]} · {h.run_id}</Typography>)}
    </Box>
    <Dialog open={!!open} onClose={()=>setDetail(null)} fullWidth>
      <DialogTitle>实际引用版本与证据</DialogTitle>
      <DialogContent sx={{overflowWrap:'anywhere'}}>{open && <>
        <Typography>版本 {detail.revision_no} · {detail.revision_id}</Typography>
        <Typography>适用条件 {detail.conditions_json}</Typography>
        {detail.evidence.map(e=><Typography key={e.source_object_id} sx={{mt:1}} variant="body2">
          {e.stance==='support'?'支持':'反例'} · {e.run_id ? '报告运行 '+e.run_id : '人工声明'} · {e.verification} · {e.source_object_id}
        </Typography>)}
      </>}</DialogContent>
    </Dialog>
  </Stack>
}
