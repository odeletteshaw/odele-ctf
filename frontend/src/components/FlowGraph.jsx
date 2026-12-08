import { useMemo } from 'react'
import { Box, Typography, Tooltip } from '@mui/material'

// 节点最终状态 → 颜色（最后一条 role 事件决定）
const STATUS_COLOR = {
  end: '#2e7d32',          // 完成
  approved: '#2e7d32',
  timeout: '#d32f2f',      // 超时
  rejected: '#d32f2f',
  interrupted: '#ed6c02',  // 上报线索中断
  skipped: '#9e9e9e',      // 依赖被跳过
  start: '#1976d2',        // 进行中
  error: '#d32f2f',
}
const STATUS_LABEL = {
  end: '完成', approved: '通过', timeout: '超时', rejected: '拒绝',
  interrupted: '中断', skipped: '跳过', start: '进行中', error: '异常',
}

// 特殊节点：fetch / plan 是前置，harvest / report / submit 是收尾，都不属于求解 DAG。
const SPECIAL = new Set(['fetch', 'plan', 'harvest', 'report', 'submit'])
const POST = ['harvest', 'report', 'submit']
const META_LABEL = { fetch: '拿题', harvest: '知识收割', report: '报告', submit: '提交' }

const NODE_W = 168
const NODE_H = 46
const HEADER_H = 24
const COL_GAP = 210
const ROW_GAP = 64

// plan 消息末尾的 JSON：{"summary": ..., "nodes": [{id, role, task, depends_on}]}
function parsePlan(text) {
  if (!text) return null
  const i = text.lastIndexOf('{"summary"')
  if (i < 0) return null
  // 从 i 起抓第一个完整 JSON 对象（截断就退化为空 nodes）
  const rest = text.slice(i)
  let depth = 0, inStr = false, esc = false, end = -1
  for (let k = 0; k < rest.length; k++) {
    const c = rest[k]
    if (inStr) {
      if (esc) esc = false
      else if (c === '\\') esc = true
      else if (c === '"') inStr = false
      continue
    }
    if (c === '"') inStr = true
    else if (c === '{') depth++
    else if (c === '}') { depth--; if (depth === 0) { end = k + 1; break } }
  }
  if (end < 0) return null
  try {
    return JSON.parse(rest.slice(0, end))
  } catch {
    return null
  }
}

// 把会话重建成「波次」：每条 plan 消息 = 一轮团队长分派。
// 一次「分派 + 拿结果」= 一个节点；同一轮里并行的任务 = 同一列里的几个节点；
// 结果流向 = plan JSON 里声明的 depends_on 边（前驱 → 后继）。
function buildGraph(session) {
  const roles = session?.roles || []
  const messages = session?.messages || []

  // 1) 节点：按 node id 去重，取最后一条事件的状态 + 最新 summary。
  const nodeMap = {}
  for (const r of roles) {
    if (!r || !r.node) continue
    const id = r.node
    if (!nodeMap[id]) nodeMap[id] = { id, name: r.name || id, status: r.status, summary: '' }
    nodeMap[id].status = r.status || nodeMap[id].status
    if (r.summary) nodeMap[id].summary = r.summary
  }

  // 2) 波次 + 结果流边：按时间序走 messages。
  const edges = new Set()
  const waveOf = {}
  let wave = -1 // -1 = 拿题之前；每遇到一条 plan 消息 +1
  for (const m of messages) {
    if (!m) continue
    if (m.kind === 'plan') {
      wave += 1
      const plan = parsePlan(m.text || '')
      if (plan) {
        for (const n of plan.nodes || []) {
          for (const dep of n.depends_on || []) {
            if (dep !== n.id) edges.add(`${dep}->${n.id}`)
          }
        }
      }
      continue
    }
    const id = m.node
    if (!id || SPECIAL.has(id)) continue
    // 求解节点归到「第一次被分派」时的轮次。
    if (!(id in waveOf)) waveOf[id] = Math.max(wave, 0)
  }

  const solveIds = Object.keys(nodeMap).filter((id) => !SPECIAL.has(id))
  for (const id of solveIds) if (!(id in waveOf)) waveOf[id] = 0

  const waves = [] // 每轮一个数组，数组内 = 并行节点
  for (const id of solveIds) {
    const w = waveOf[id]
    while (waves.length <= w) waves.push([])
    waves[w].push(id)
  }
  for (const w of waves) w.sort()

  return {
    nodeMap,
    waves,
    edges,
    hasFetch: nodeMap['fetch'] != null,
    meta: POST.filter((id) => nodeMap[id]),
  }
}

// 列 = [拿题?] + 各轮 + [收尾?]；最左列固定 x=12，每列固定宽度。
function layout(graph) {
  const { nodeMap, waves, edges, hasFetch, meta } = graph
  const columns = []
  if (hasFetch) columns.push({ kind: 'fetch', ids: ['fetch'] })
  waves.forEach((ids, i) => columns.push({ kind: 'wave', round: i, ids }))
  if (meta.length) columns.push({ kind: 'post', ids: meta })

  const pos = {}      // id -> {x, y}
  const headers = []  // {x, y, kind, text}
  let x = 12
  for (const col of columns) {
    headers.push({
      x, y: 12, kind: col.kind,
      text: col.kind === 'fetch' ? '拿题'
        : col.kind === 'post' ? '收尾'
        : `团队长 · 第${col.round + 1}轮`,
    })
    let y = 12 + HEADER_H + 8
    for (const id of col.ids) {
      pos[id] = { x, y }
      y += ROW_GAP
    }
    x += COL_GAP
  }

  const maxNodes = Math.max(0, ...columns.map((c) => c.ids.length))
  const width = x - COL_GAP + NODE_W + 24
  const height = 12 + HEADER_H + 8 + maxNodes * ROW_GAP + 24

  // 结果流边只保留两端都有节点的；收尾列内 harvest→report→submit 用虚线竖箭头表达顺序。
  const edgePairs = [...edges]
    .map((e) => e.split('->'))
    .filter(([a, b]) => pos[a] && pos[b] && a !== b)
  const postChain = meta.length > 1
    ? meta.slice(0, -1).map((id, i) => [id, meta[i + 1]])
    : []

  // 无显式 depends_on 的求解节点：从上一轮头（团队长）补一条更淡的隐含箭头，
  // 表达「团队长据上一轮结果追加分派」（headers[i] 与 columns[i] 一一对应）。
  const incoming = new Set(edgePairs.map(([, b]) => b))
  const implicitEdges = []
  for (let c = 1; c < columns.length; c++) {
    const col = columns[c]
    const prev = headers[c - 1]
    if (col.kind !== 'wave' || !prev || (prev.kind !== 'wave' && prev.kind !== 'fetch')) continue
    for (const id of col.ids) {
      if (!incoming.has(id)) {
        implicitEdges.push({
          from: { x: prev.x + NODE_W, y: prev.y + HEADER_H / 2 },
          to: id,
        })
      }
    }
  }

  return { pos, headers, width, height, edgePairs, postChain, implicitEdges, nodeMap }
}

export default function FlowGraph({ session }) {
  const graph = useMemo(() => buildGraph(session), [session])
  const { pos, headers, width, height, edgePairs, postChain, implicitEdges, nodeMap } =
    useMemo(() => layout(graph), [graph])

  if (!headers.length) {
    return <Typography color="text.secondary" sx={{ p: 2 }}>（还没有流程数据）</Typography>
  }

  const label = (n) => {
    if (META_LABEL[n.id]) return META_LABEL[n.id]
    const name = (n.name || '').replace(/(侦察员|专家|平台|团队长|收集员|收割员)/g, '').trim()
    return name ? `${name} · ${n.id}` : n.id
  }
  const isMeta = (id) => META_LABEL[id] != null

  const HEADER_FILL = {
    fetch: '#eceff1', wave: '#e8f5e9', post: '#fff3e0',
  }
  const HEADER_STROKE = {
    fetch: '#90a4ae', wave: '#a5d6a7', post: '#ffcc80',
  }
  const HEADER_TEXT = {
    fetch: '#455a64', wave: '#2e7d32', post: '#e65100',
  }

  return (
    <Box sx={{ overflow: 'auto', height: '100%', p: 2 }}>
      <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mb: 1 }}>
        从左到右 = 团队长逐轮分派（每列一轮，同轮并行）；实线 = 结果传给下游（depends_on）；虚线 = 团队长据上一轮结果追加分派；悬停看摘要。
      </Typography>
      <svg width={width} height={height} style={{ display: 'block', background: '#fafafa', borderRadius: 8 }}>
        <defs>
          <marker id="arrow" markerWidth="8" markerHeight="8" refX="7" refY="4" orient="auto">
            <path d="M0,0 L8,4 L0,8 Z" fill="#90a4ae" />
          </marker>
          <marker id="arrow-dot" markerWidth="8" markerHeight="8" refX="7" refY="4" orient="auto">
            <path d="M0,0 L8,4 L0,8 Z" fill="#b0bec5" />
          </marker>
        </defs>

        {/* 团队长推进：轮次头之间的虚线（拿题 → 第1轮 → … → 收尾） */}
        {headers.map((h, i) => {
          const next = headers[i + 1]
          if (!next) return null
          const x1 = h.x + NODE_W, y1 = h.y + HEADER_H / 2
          const x2 = next.x, y2 = next.y + HEADER_H / 2
          const mx = (x1 + x2) / 2
          return (
            <path key={`spine-${i}`} d={`M${x1},${y1} C${mx},${y1} ${mx},${y2} ${x2},${y2}`}
              fill="none" stroke="#b0bec5" strokeWidth={1.2} strokeDasharray="4 3" markerEnd="url(#arrow-dot)" />
          )
        })}

        {/* 结果流边（depends_on） */}
        {edgePairs.map(([a, b], i) => {
          const p = pos[a], q = pos[b]
          const x1 = p.x + NODE_W, y1 = p.y + NODE_H / 2
          const x2 = q.x, y2 = q.y + NODE_H / 2
          const mx = (x1 + x2) / 2
          return (
            <path key={`e-${i}`} d={`M${x1},${y1} C${mx},${y1} ${mx},${y2} ${x2},${y2}`}
              fill="none" stroke="#90a4ae" strokeWidth={1.4} markerEnd="url(#arrow)" />
          )
        })}

        {/* 隐含分派边：无显式 depends_on 的节点，从上一轮团队长头接一条更淡的虚线 */}
        {implicitEdges.map((e, i) => {
          const q = pos[e.to]
          const x1 = e.from.x, y1 = e.from.y
          const x2 = q.x, y2 = q.y + NODE_H / 2
          const mx = (x1 + x2) / 2
          return (
            <path key={`im-${i}`} d={`M${x1},${y1} C${mx},${y1} ${mx},${y2} ${x2},${y2}`}
              fill="none" stroke="#c5cae0" strokeWidth={1.1} strokeDasharray="3 3" markerEnd="url(#arrow-dot)" />
          )
        })}

        {/* 收尾列内 harvest→report→submit 顺序（虚线竖箭头） */}
        {postChain.map(([a, b], i) => {
          const p = pos[a], q = pos[b]
          return (
            <path key={`post-${i}`} d={`M${p.x + NODE_W / 2},${p.y + NODE_H} L${q.x + NODE_W / 2},${q.y}`}
              fill="none" stroke="#bcaaa4" strokeWidth={1.2} strokeDasharray="4 3" markerEnd="url(#arrow-dot)" />
          )
        })}

        {/* 轮次头 */}
        {headers.map((h) => (
          <g key={`h-${h.x}-${h.kind}`} transform={`translate(${h.x},${h.y})`}>
            <rect width={NODE_W} height={HEADER_H} rx={6}
              fill={HEADER_FILL[h.kind]} stroke={HEADER_STROKE[h.kind]} strokeWidth={1} />
            <text x={NODE_W / 2} y={HEADER_H / 2 + 4} fontSize={11} fontWeight={600}
              textAnchor="middle" fill={HEADER_TEXT[h.kind]}>{h.text}</text>
          </g>
        ))}

        {/* 节点 */}
        {Object.entries(pos).map(([id, p]) => {
          const n = nodeMap[id]
          const meta = isMeta(id)
          const color = meta ? '#8d6e63' : (STATUS_COLOR[n.status] || '#607d8b')
          const st = meta ? '' : (STATUS_LABEL[n.status] || n.status || '')
          return (
            <Tooltip key={id} title={n.summary ? `${n.name} · ${id}：${n.summary}` : `${n.name} · ${id}`} arrow>
              <g transform={`translate(${p.x},${p.y})`}>
                <rect width={NODE_W} height={NODE_H} rx={8} fill="#fff"
                  stroke={color} strokeWidth={meta ? 1.5 : 2} strokeDasharray={meta ? '4 3' : undefined} />
                <text x={12} y={20} fontSize={12} fontWeight={600} fill="#263238">{label(n)}</text>
                {st && <text x={12} y={36} fontSize={11} fill={color}>{st}</text>}
              </g>
            </Tooltip>
          )
        })}
      </svg>
    </Box>
  )
}
