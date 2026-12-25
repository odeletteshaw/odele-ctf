import { useEffect, useMemo, useState } from 'react'
import { Paper, Typography, Chip, Stack, Box, TextField, IconButton, InputAdornment, Tooltip, Alert } from '@mui/material'
import SearchIcon from '@mui/icons-material/Search'
import DeleteIcon from '@mui/icons-material/Delete'
import { getMemoryLessons, deleteMemoryLesson } from '../api.js'

const DIR_LABEL = { web: 'Web', crypto: 'Crypto', misc: 'Misc', forensics: '取证',
  pwn: 'Pwn', reverse: '逆向', ai: 'AI', cloud: '云', blockchain: '区块链',
  ics: '工控', iot: 'IoT', ir: '应急', pentest: '渗透' }

export default function LegacyMemoryPage({ initial }) {
  const [error, setError] = useState("")
  const [lessons, setLessons] = useState(initial ?? null)
  const [cat, setCat] = useState('')
  const [q, setQ] = useState('')

  const load = async () => {
    const d = await getMemoryLessons()
    setLessons(d.lessons)
    setError("")
  }
  useEffect(() => { if (!initial) load().catch(e => setError(e.message)) }, [initial])

  const cats = useMemo(() => [...new Set((lessons ?? []).map((l) => l.category))].sort(), [lessons])
  const filtered = useMemo(() => {
    const needle = q.trim().toLowerCase()
    return (lessons ?? []).filter((l) => {
      if (cat && l.category !== cat) return false
      if (needle && !`${l.signal} ${l.action} ${l.pitfall}`.toLowerCase().includes(needle)) return false
      return true
    })
  }, [lessons, cat, q])

  if (!lessons) return <Alert severity={error ? "error" : "info"}>{error || '正在加载旧版记忆…'}</Alert>

  const remove = async (id) => {
    if (!confirm('删除这条教训？')) return
    try { await deleteMemoryLesson(id); await load() } catch (e) { setError(e.message) }
  }

  return (
    <Box>
      {error && <Alert severity="error">{error}</Alert>}
      <Typography variant="h6" sx={{ fontWeight: 700 }}>记忆</Typography>
      <Typography variant="body2" color="text.secondary">
        当前使用旧版经验接口。此处仅显示经验记录，未提供 P1 候选审核、版本和反馈。
      </Typography>

      <Stack direction="row" spacing={1.5} sx={{ mt: 2, mb: 1.5 }} alignItems="center" flexWrap="wrap" useFlexGap>
        <TextField size="small" placeholder="搜索教训…" value={q}
          onChange={(e) => setQ(e.target.value)} sx={{ width: 240 }}
          InputProps={{ startAdornment: <InputAdornment position="start"><SearchIcon fontSize="small" /></InputAdornment> }} />
        <Stack direction="row" spacing={0.5} flexWrap="wrap" useFlexGap>
          {['', ...cats].map((c) => (
            <Chip key={c} size="small" clickable
              label={c === '' ? `全部 ${lessons.length}` : (DIR_LABEL[c] || c)}
              color={cat === c ? 'secondary' : 'default'}
              variant={cat === c ? 'filled' : 'outlined'}
              onClick={() => setCat(c)} />
          ))}
        </Stack>
      </Stack>

      {!filtered.length && <Alert severity="info">没有匹配的教训</Alert>}

      <Stack spacing={1}>
        {filtered.map((l) => (
          <Paper key={l.id} sx={{ p: 1.5 }}>
            <Stack direction="row" spacing={0.75} alignItems="center" flexWrap="wrap" useFlexGap>
              <Chip size="small" color="primary" label={DIR_LABEL[l.category] || l.category} />
              <Typography variant="subtitle2" sx={{ flex: 1, minWidth: 200 }}>{l.signal}</Typography>
              <Chip size="small" variant="outlined" label={`复现 ${l.count}`} />
              <Chip size="small" color={l.success ? 'success' : 'default'} label={l.success ? '有效' : '存疑'} />
              <Tooltip title="删除">
                <IconButton size="small" color="error" onClick={() => remove(l.id)}>
                  <DeleteIcon fontSize="small" />
                </IconButton>
              </Tooltip>
            </Stack>
            <Typography variant="body2" sx={{ mt: 0.75 }}>做法：{l.action}</Typography>
            {l.pitfall && (
              <Typography variant="body2" color="text.secondary" sx={{ mt: 0.5 }}>坑：{l.pitfall}</Typography>
            )}
          </Paper>
        ))}
      </Stack>
    </Box>
  )
}
