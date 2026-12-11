import { useEffect, useState } from 'react'
import {
  Paper, Typography, Button, Stack, TextField, IconButton, Tooltip, Divider,
  Table, TableBody, TableCell, TableHead, TableRow, Alert, MenuItem,
  Box, List, ListItemButton, ListItemText,
} from '@mui/material'
import SaveIcon from '@mui/icons-material/Save'
import DeleteSweepIcon from '@mui/icons-material/DeleteSweep'
import DeleteIcon from '@mui/icons-material/Delete'
import AddIcon from '@mui/icons-material/Add'
import {
  getConfig, updateConfig, listTokens, addToken, deleteToken, clearFailed,
  getDirectionTokens, setDirectionTokens, getLlmKeys, addLlmKey, deleteLlmKey, setLlmKeyAliases, setLlmKeyDirections,
} from '../api.js'

const DIRECTIONS = ['web', 'pwn', 'crypto', 'misc', 'reverse', 'others']
const DIR_LABELS = { web: 'web', pwn: 'pwn', crypto: 'crypto', misc: 'misc', reverse: 'reverse', others: '其它' }

const MENU = [
  { id: 'llm', label: '大模型（LLM）' },
  { id: 'ctf2', label: 'CTF2 平台' },
  { id: 'storage', label: '存储与清理' },
]

function Section({ title, children }) {
  return (
    <Paper sx={{ p: 3, mb: 2 }}>
      <Typography variant="h6" sx={{ mb: 2 }}>{title}</Typography>
      {children}
    </Paper>
  )
}

export default function ConfigPage() {
  const [tab, setTab] = useState('llm')
  const [cfg, setCfg] = useState(null)
  const [tokens, setTokens] = useState([])
  const [newToken, setNewToken] = useState('')
  const [saved, setSaved] = useState(false)
  const [dirTokens, setDirTokens] = useState({})
  const [llmKeys, setLlmKeys] = useState([])
  const [llmKeyDirs, setLlmKeyDirs] = useState({})
  const [newLlmKey, setNewLlmKey] = useState('')
  const [form, setForm] = useState({ model: '', api_base: '', api_key: '', api_timeout: '' })

  const load = async () => {
    const c = await getConfig()
    setCfg(c)
    setTokens(c.token_hints || [])
    setForm({
      model: c.model || '',
      api_base: c.api_base || '',
      api_key: '',
      api_timeout: String(c.api_timeout ?? ''),
    })
    try {
      const dt = await getDirectionTokens()
      setDirTokens(dt.direction_tokens || {})
    } catch { /* ignore */ }
    try {
      const lk = await getLlmKeys()
      setLlmKeys(lk.keys || [])
      setLlmKeyDirs(lk.llm_key_directions || {})
    } catch { /* ignore */ }
  }
  useEffect(() => { load() }, [])

  if (!cfg) return null

  const save = async () => {
    const body = {
      model: form.model.trim(),
      api_base: form.api_base.trim(),
      api_timeout: form.api_timeout ? Number(form.api_timeout) : null,
      api_key: form.api_key.trim(),  // blank = keep the stored key
    }
    const c = await updateConfig(body)
    setCfg(c)
    setForm((f) => ({ ...f, api_key: '' }))
    setSaved(true)
    setTimeout(() => setSaved(false), 2500)
  }

  const add = async () => {
    if (!newToken.trim()) return
    const r = await addToken(newToken.trim())
    setTokens(r.tokens)
    setNewToken('')
    load()
  }

  const remove = async (index) => {
    const r = await deleteToken(index)
    setTokens(r.tokens)
    load()
  }

  const saveDirTokens = async () => {
    await setDirectionTokens(dirTokens)
    alert('已保存 token 绑定')
  }

  const saveLlmKeyDirs = async () => {
    await setLlmKeyDirections(llmKeyDirs)
    alert('已保存 LLM key 绑定')
  }

  const addLlm = async () => {
    if (!newLlmKey.trim()) return
    const r = await addLlmKey(newLlmKey.trim())
    setLlmKeys(r.keys)
    setNewLlmKey('')
  }
  const removeLlm = async (fullIndex) => {
    // llmKeys 后端按「额外 key 池」索引删除：全列表 index 0 是 primary，1+ 才是池子。
    const r = await deleteLlmKey(fullIndex - 1)
    setLlmKeys(r.keys)
  }
  const setAlias = (index, alias) => {
    setLlmKeys((ks) => ks.map((k) => (k.index === index ? { ...k, alias } : k)))
  }
  const saveAliases = async () => {
    const mapping = {}
    llmKeys.forEach((k) => { if (k.alias) mapping[k.index] = k.alias })
    await setLlmKeyAliases(mapping)
    alert('已保存别名')
  }

  const rows = [
    ['数据库', cfg.db_path],
    ['记忆池', `${cfg.memory_count} 条`],
    ['失败黑名单', `${cfg.failed_count} 道`],
  ]

  return (
    <Box sx={{ display: 'flex', gap: 2, height: 'calc(100vh - 96px)', minHeight: 560 }}>
      {/* 左侧菜单 */}
      <Paper sx={{ width: 200, flexShrink: 0 }}>
        <List dense>
          {MENU.map((m) => (
            <ListItemButton key={m.id} selected={tab === m.id} onClick={() => setTab(m.id)}
              sx={{ borderRadius: 1, mb: 0.25 }}>
              <ListItemText primary={m.label} />
            </ListItemButton>
          ))}
        </List>
      </Paper>

      {/* 右侧内容 */}
      <Box sx={{ flex: 1, minWidth: 0, overflow: 'auto' }}>
        {tab === 'llm' && (
          <>
            <Section title="模型与 API">
              <Stack spacing={2}>
                <Stack direction="row" spacing={2}>
                  <TextField fullWidth label="模型" value={form.model}
                    onChange={(e) => setForm({ ...form, model: e.target.value })} />
                  <TextField fullWidth label="API Base" value={form.api_base}
                    onChange={(e) => setForm({ ...form, api_base: e.target.value })} />
                </Stack>
                <Stack direction="row" spacing={2}>
                  <TextField fullWidth type="password" label="API Key"
                    value={form.api_key} autoComplete="off"
                    placeholder={cfg.api_key || '未设置'}
                    helperText="留空表示不修改；填写则覆盖（primary #0）"
                    onChange={(e) => setForm({ ...form, api_key: e.target.value })} />
                  <TextField type="number" label="超时（秒）" value={form.api_timeout}
                    onChange={(e) => setForm({ ...form, api_timeout: e.target.value })}
                    sx={{ minWidth: 160 }} />
                </Stack>
                <Stack direction="row" spacing={1} alignItems="center">
                  <Button variant="contained" startIcon={<SaveIcon />} onClick={save}>保存</Button>
                  {saved && <Alert severity="success" sx={{ py: 0 }}>已保存，对新建任务生效</Alert>}
                </Stack>
              </Stack>
            </Section>

            <Section title="LLM Key 池（多 key 分摊并发）">
              <Typography variant="body2" color="text.secondary" sx={{ mb: 1 }}>
                给每个 key 起个别名（如「主用」「备用1」），方便在流量/用量里对应。#0 是 primary（key 值在上面「模型与 API」里改）。
              </Typography>
              <Stack spacing={1} sx={{ mb: 2 }}>
                {llmKeys.map((k) => (
                  <Stack key={k.index} direction="row" spacing={1} alignItems="center">
                    <Typography variant="body2" sx={{ fontFamily: 'Menlo,monospace', width: 150, flexShrink: 0 }}>
                      #{k.index}  {k.hint}
                    </Typography>
                    <TextField size="small" fullWidth label="别名" value={k.alias || ''} placeholder="主用 / 备用1"
                      onChange={(e) => setAlias(k.index, e.target.value)} />
                    {k.index > 0 && (
                      <Tooltip title="删除">
                        <IconButton size="small" color="error" onClick={() => removeLlm(k.index)}>
                          <DeleteIcon fontSize="small" />
                        </IconButton>
                      </Tooltip>
                    )}
                  </Stack>
                ))}
              </Stack>
              <Button variant="contained" startIcon={<SaveIcon />} onClick={saveAliases} sx={{ mb: 2 }}>保存别名</Button>
              <Divider sx={{ my: 1 }} />
              <Stack direction="row" spacing={1}>
                <TextField size="small" fullWidth type="password" label="新增 LLM key" value={newLlmKey}
                  autoComplete="off" onChange={(e) => setNewLlmKey(e.target.value)}
                  onKeyDown={(e) => e.key === 'Enter' && addLlm()} />
                <Button variant="outlined" startIcon={<AddIcon />} onClick={addLlm}>添加</Button>
              </Stack>
            </Section>

            <Section title="LLM Key 方向绑定">
              <Typography variant="body2" color="text.secondary" sx={{ mb: 1 }}>
                给方向绑定 LLM key；「primary」= 用 #0 主 key。
              </Typography>
              <Table size="small" sx={{ tableLayout: 'fixed' }}>
                <TableHead>
                  <TableRow>
                    <TableCell sx={{ width: 140 }}>方向</TableCell>
                    <TableCell>LLM Key</TableCell>
                  </TableRow>
                </TableHead>
                <TableBody>
                  {DIRECTIONS.map((d) => (
                    <TableRow key={d}>
                      <TableCell sx={{ fontFamily: 'Menlo,monospace' }}>{DIR_LABELS[d] || d}</TableCell>
                      <TableCell>
                        <TextField select size="small" fullWidth value={llmKeyDirs[d] ?? ''}
                          onChange={(e) => setLlmKeyDirs({ ...llmKeyDirs, [d]: e.target.value === '' ? undefined : parseInt(e.target.value, 10) })}>
                          <MenuItem value="">primary</MenuItem>
                          {llmKeys.filter((k) => k.index > 0).map((k) => (
                            <MenuItem key={k.index} value={k.index}>#{k.index} {k.alias || k.hint}</MenuItem>
                          ))}
                        </TextField>
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
              <Button variant="contained" startIcon={<SaveIcon />} sx={{ mt: 2 }} onClick={saveLlmKeyDirs}>保存绑定</Button>
            </Section>
          </>
        )}

        {tab === 'ctf2' && (
          <>
            <Section title="平台 Token（CTF2）">
              <Stack spacing={1}>
                {tokens.map((t) => (
                  <Stack key={t.index} direction="row" spacing={1} alignItems="center">
                    <Typography variant="body2" sx={{ fontFamily: 'Menlo,monospace', flexGrow: 1 }}>
                      #{t.index}  {t.hint}
                    </Typography>
                    <Tooltip title="删除">
                      <IconButton size="small" color="error" onClick={() => remove(t.index)}>
                        <DeleteIcon fontSize="small" />
                      </IconButton>
                    </Tooltip>
                  </Stack>
                ))}
                {!tokens.length && (
                  <Typography variant="body2" color="text.secondary">暂无 token（可回退使用 .env）</Typography>
                )}
                <Divider sx={{ my: 1 }} />
                <Stack direction="row" spacing={1}>
                  <TextField size="small" fullWidth label="新增 token" value={newToken}
                    autoComplete="off" onChange={(e) => setNewToken(e.target.value)}
                    onKeyDown={(e) => e.key === 'Enter' && add()} />
                  <Button variant="outlined" startIcon={<AddIcon />} onClick={add}>添加</Button>
                </Stack>
              </Stack>
            </Section>

            <Section title="CTF2 Token 方向绑定">
              <Typography variant="body2" color="text.secondary" sx={{ mb: 1 }}>
                给方向绑定 CTF2 token（打题用哪个 agent 身份）；「不限」= 按页面选择/自动挑。
              </Typography>
              <Table size="small" sx={{ tableLayout: 'fixed' }}>
                <TableHead>
                  <TableRow>
                    <TableCell sx={{ width: 140 }}>方向</TableCell>
                    <TableCell>Token</TableCell>
                  </TableRow>
                </TableHead>
                <TableBody>
                  {DIRECTIONS.map((d) => (
                    <TableRow key={d}>
                      <TableCell sx={{ fontFamily: 'Menlo,monospace' }}>{DIR_LABELS[d] || d}</TableCell>
                      <TableCell>
                        <TextField select size="small" fullWidth value={dirTokens[d] ?? ''}
                          onChange={(e) => setDirTokens({ ...dirTokens, [d]: e.target.value === '' ? undefined : parseInt(e.target.value, 10) })}>
                          <MenuItem value="">不限</MenuItem>
                          {tokens.map((t) => <MenuItem key={t.index} value={t.index}>#{t.index} {t.hint}</MenuItem>)}
                        </TextField>
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
              <Button variant="contained" startIcon={<SaveIcon />} sx={{ mt: 2 }} onClick={saveDirTokens}>保存绑定</Button>
            </Section>
          </>
        )}

        {tab === 'storage' && (
          <Section title="存储与清理">
            <Table size="small">
              <TableBody>
                {rows.map(([k, v]) => (
                  <TableRow key={k}>
                    <TableCell sx={{ color: 'text.secondary', width: 160 }}>{k}</TableCell>
                    <TableCell sx={{ fontFamily: 'Menlo,monospace' }}>{v}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
            <Button color="error" startIcon={<DeleteSweepIcon />} sx={{ mt: 2 }}
              onClick={() => clearFailed().then((r) => { alert(`清除了 ${r.cleared} 条`); load() })}>
              清空失败黑名单
            </Button>
            <Typography variant="body2" color="text.secondary" sx={{ mt: 2 }}>
              配置保存在本地数据库（文件权限 0600），页面保存后对新建任务生效；.env 仅作首次回退。
            </Typography>
          </Section>
        )}
      </Box>
    </Box>
  )
}
