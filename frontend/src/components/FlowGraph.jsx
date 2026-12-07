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

// 特殊节点：fetch / plan 是前置，harvest / report / submit 是收尾，都不在 plan 的 DAG 里。
const SPECIAL = new Set(['fetch', 'plan', 'harvest', 'report', 'submit'])

const NODE_W = 168
const NODE_H = 46
const COL_GAP = 230
const ROW_GAP = 64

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

  // 2) DAG 边：合并所有 plan 消息里的 depends_on。
  const edgeSet = new Set()
  for (const m of messages) {
    if (m.kind !== 'plan') continue
    const plan = parsePlan(m.text)
    if (!plan) continue
    for (const n of plan.nodes || []) {
      for (const dep of n.depends_on || []) {
        if (dep !== n.id) edgeSet.add(`${dep}->${n.id}`)
      }
    }
  }

  const ids = Object.keys(nodeMap)
  const solve = ids.filter((id) => !SPECIAL.has(id))

  // 3) 收尾链路：最后一批求解节点 → harvest → report → submit（按 roles 里出现的顺序）。
  const termChain = ['harvest', 'report', 'submit'].filter((id) => nodeMap[id])
  const tailEdges = []
  if (termChain.length) {
    let prev = termChain[0]
    for (const id of termChain.slice(1)) {
      tailEdges.push([prev, id])
      prev = id
    }
    // 所有「没有出边」的求解节点接到 harvest
    for (const id of solve) {
      if (![...edgeSet].some((e) => e.startsWith(`${id}->`))) {
        tailEdges.push([id, termChain[0]])
      }
    }
  }

  // 4) 前置链路：fetch → plan → 没有入边的求解节点。
  const headEdges = []
  if (nodeMap['fetch'] && nodeMap['plan']) headEdges.push(['fetch', 'plan'])
  const solveIn = new Set([...edgeSet].map((e) => e.split('->')[1]))
  for (const id of solve) {
    if (!solveIn.has(id) && !edgeSet.has(`fetch->${id}`) && !edgeSet.has(`plan->${id}`)) {
      headEdges.push([nodeMap['plan'] ? 'plan' : 'fetch', id])
    }
  }

  const edges = [...edgeSet].map((e) => e.split('->'))
    .concat(tailEdges).concat(headEdges)
    .filter(([a, b]) => nodeMap[a] && nodeMap[b] && a !== b)
    // 去重
    .filter((e, i, arr) => arr.findIndex((x) => x[0] === e[0] && x[1] === e[1]) === i)

  return { nodes: Object.values(nodeMap), edges }
}

// 拓扑分层（按入度）。有环则兜底到 0。
function layout(nodes, edges) {
  const adj = {}
  const indeg = {}
  for (const n of nodes) { adj[n.id] = []; indeg[n.id] = 0 }
  for (const [a, b] of edges) {
    if (adj[a]) adj[a].push(b)
    if (indeg[b] !== undefined) indeg[b]++
  }
  const layer = {}
  const queue = nodes.filter((n) => indeg[n.id] === 0)
  for (const n of queue) layer[n.id] = 0
  const seen = new Set(queue.map((n) => n.id))
  while (queue.length) {
    const cur = queue.shift()
    for (const nb of adj[cur.id] || []) {
      if (--indeg[nb] === 0 && !seen.has(nb)) {
        seen.add(nb)
        layer[nb] = Math.max(layer[nb] || 0, (layer[cur.id] || 0) + 1)
        queue.push(nb)
      }
    }
  }
  for (const n of nodes) if (layer[n.id] === undefined) layer[n.id] = 0

  // 每层横向排开
  const byLayer = {}
  for (const n of nodes) (byLayer[layer[n.id]] ||= []).push(n)
  const pos = {}
  for (const L of Object.keys(byLayer)) {
    byLayer[L].sort((a, b) => a.id.localeCompare(b.id))
    byLayer[L].forEach((n, i) => {
      pos[n.id] = { x: 12 + Number(L) * COL_GAP, y: 12 + i * ROW_GAP }
    })
  }
  return { pos, maxLayer: Object.keys(byLayer).length }
}

export default function FlowGraph({ session }) {
  const { nodes, edges } = useMemo(() => buildGraph(session), [session])
  const { pos, maxLayer } = useMemo(() => layout(nodes, edges), [nodes, edges])

  if (!nodes.length) {
    return <Typography color="text.secondary" sx={{ p: 2 }}>（还没有流程数据）</Typography>
  }

  const maxX = Math.max(...nodes.map((n) => pos[n.id].x)) + NODE_W + 24
  const maxY = Math.max(...nodes.map((n) => pos[n.id].y)) + NODE_H + 24

  const label = (n) => {
    const name = (n.name || '').replace(/(侦察员|专家|平台|团队长|收集员|收割员)/g, '').trim()
    return name ? `${name} · ${n.id}` : n.id
  }

  return (
    <Box sx={{ p: 2, overflow: 'auto', height: '100%' }}>
      <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mb: 1 }}>
        节点按依赖分列（左→右），颜色=最终状态；悬停看摘要。
      </Typography>
      <Box sx={{ overflow: 'auto' }}>
        <svg width={maxX} height={maxY} style={{ display: 'block', background: '#fafafa', borderRadius: 8 }}>
          <defs>
            <marker id="arrow" markerWidth="8" markerHeight="8" refX="7" refY="4" orient="auto">
              <path d="M0,0 L8,4 L0,8 Z" fill="#90a4ae" />
            </marker>
          </defs>
          {edges.map(([a, b], i) => {
            const p = pos[a], q = pos[b]
            if (!p || !q) return null
            const x1 = p.x + NODE_W, y1 = p.y + NODE_H / 2
            const x2 = q.x, y2 = q.y + NODE_H / 2
            const mx = (x1 + x2) / 2
            return (
              <path key={i} d={`M${x1},${y1} C${mx},${y1} ${mx},${y2} ${x2},${y2}`}
                fill="none" stroke="#90a4ae" strokeWidth={1.4} markerEnd="url(#arrow)" />
            )
          })}
          {nodes.map((n) => {
            const p = pos[n.id]
            const color = STATUS_COLOR[n.status] || '#607d8b'
            const st = STATUS_LABEL[n.status] || n.status || ''
            return (
              <Tooltip key={n.id} title={n.summary ? `${n.name} · ${n.id}：${n.summary}` : `${n.name} · ${n.id}`} arrow>
                <g transform={`translate(${p.x},${p.y})`}>
                  <rect width={NODE_W} height={NODE_H} rx={8} fill="#fff"
                    stroke={color} strokeWidth={2} />
                  <text x={12} y={20} fontSize={12} fontWeight={600} fill="#263238">
                    {label(n)}
                  </text>
                  <text x={12} y={36} fontSize={11} fill={color}>{st}</text>
                </g>
              </Tooltip>
            )
          })}
        </svg>
      </Box>
    </Box>
  )
}
