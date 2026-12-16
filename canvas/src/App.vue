<script setup>
// V6-B 画布（UI v2，交互骨架向成品工具对齐）：
// 顶部项目栏（保存/撤销重做/新建打开/运行 + 环境体检徽标）
// / 左侧节点库（分类+搜索+可折叠）/ 中间 Vue Flow 无限画布（空画布引导+小地图）
// / 右侧属性+资产页签 / 底部状态条（运行状态/错误/计费）。
// 状态：图文档以 vue-flow 节点/边为唯一事实源（保存时映射为 API 文档）；
// 运行状态在 node.data.rt（不随图保存）；自动保存 2s 防抖；undo/redo 快照式。
import { ref, reactive, computed, onMounted, onBeforeUnmount, watch, nextTick } from 'vue'
import { VueFlow, useVueFlow } from '@vue-flow/core'
import { Background } from '@vue-flow/background'
import { Controls } from '@vue-flow/controls'
import { MiniMap } from '@vue-flow/minimap'
import NodeCard from './components/NodeCard.vue'
import InspectorPanel from './components/InspectorPanel.vue'
import AssetsPanel from './components/AssetsPanel.vue'
import NodeLibrary from './components/NodeLibrary.vue'
import StatusBar from './components/StatusBar.vue'
import EnvCheckCard from './components/EnvCheckCard.vue'
import DesktopTitlebar from './components/DesktopTitlebar.vue'
import CloudLoginGate from './components/CloudLoginGate.vue'
import SevenImportModal from './components/SevenImportModal.vue'
import CanvasContextMenu from './components/CanvasContextMenu.vue'
import { rid } from './lib/ids'
import { api } from './lib/api'
import { openRunStream } from './lib/sse'
import { createCtxMenu } from './lib/ctxMenu'
import { parseSevenCtx } from './lib/entryCtx'
import { loadRegistry, def, allTypes, defaultParams, canConnect, PARAM_SPECS } from './lib/registry'
import { OVERALL_TEXT } from './lib/envReport'
import { DESKTOP_BUILD } from './lib/envCaps'

const TERMINAL_RUN = ['succeeded', 'failed', 'cancelled']
// 最近画布记忆：打开/保存成功时记录 graph id，下次启动自动恢复（404/网络错误则静默清除）。
const LAST_GRAPH_KEY = 'v6b:lastGraph'
const appVersion = new URLSearchParams(location.search).get('v') || ''

// ---------------- 基础状态 ----------------
const ready = ref(false)
const showLibrary = ref(true)
const showSide = ref(true)
const showCloudGate = ref(DESKTOP_BUILD && localStorage.getItem('v6b-usage-mode') !== 'local')
const authError = ref(false)
const bootError = ref('')
const graphMeta = reactive({ id: '', title: '未命名画布', version: 0,
                             viewport: { x: 0, y: 0, zoom: 1 } })
const vfNodes = ref([])
const vfEdges = ref([])
const dirty = ref(false)
const saving = ref(false)

const selection = reactive({ node: null, count: 0 })
const run = reactive({ id: '', status: '', mode: '', chargedTotal: 0, partial: false,
                       estimate: null })
const assets = ref([])
const estimate = ref(null)
const balance = ref(null)
const toasts = ref([])
const showOpen = ref(false)
const showSevenImport = ref(false)  // 七步项目导入弹层（单向桥接 v1）
const graphList = ref([])
const undoStack = ref([])
const redoStack = ref([])
const lastError = ref('')          // 最近一次运行错误（状态条展示，不打断画布）
const sideTab = ref('props')       // 右侧面板页签：props | assets
const envDrawer = ref(false)       // 环境体检抽屉（右上角徽标展开）
// 右键菜单（画布/节点/边共用一个实例；状态与动作见 lib/ctxMenu.js）
const ctx = createCtxMenu()
// 七步页入口上下文（/canvas?project_id=&episode_no=）：仅用于预选导入弹层
const sevenCtx = parseSevenCtx(location.search)

// 本地环境体检（B2-D D1 首发亮点）：EnvCheckCard 聚合合成报告后回传摘要，
// 供顶部徽标与「运行前 readiness 提示」使用（示例数据；绝不据此阻塞运行，见 startRun）。
const envSummary = ref(null)
function onEnvSummary(s) { envSummary.value = s }

// 徽标态：加载中 / 未启用 / 需登录 / 按 worst 映射（ok 绿 / missing 黄 / blocked 红 / unknown 灰）。
const envBadge = computed(() => {
  const s = envSummary.value
  if (!s) return { cls: 'dim', text: '体检…' }
  if (s.state === 'notEnabled') return { cls: 'dim', text: '体检未启用' }
  if (s.state === 'authNeeded') return { cls: 'warn', text: '体检需登录' }
  const map = { ok: 'ok', missing: 'warn', blocked: 'bad', unknown: 'dim' }
  return { cls: map[s.worst] || 'dim',
           text: '体检：' + (OVERALL_TEXT[s.worst] || s.worst) }
})

// 注意：App 是 <VueFlow> 的父组件（不在其内部），必须用固定 id 共享同一个
// flow 实例，否则 useVueFlow() 会新建隔离实例，onConnect/选中态等全部失联。
const FLOW_ID = 'v6b-canvas'
const { onConnect, onMoveEnd, fitView,
        getSelectedNodes, getSelectedEdges, removeNodes, removeEdges,
        screenToFlowCoordinate, setViewport } = useVueFlow(FLOW_ID)
let es = null            // EventSource
let saveTimer = null
let estTimer = null
const loginUrl = import.meta.env.VITE_LOGIN_URL
  || (location.port === '5173'
    ? 'http://' + location.hostname + ':8507/login'
    : '/login')
const v6Url = import.meta.env.VITE_V6_URL
  || ((location.port === '5173' || location.port === '5174')
    ? 'http://' + location.hostname + ':8507/'
    : '/v6/')

function goV6() {
  const target = v6Url
  try {
    if (window.top && window.top !== window.self) window.top.location.href = target
    else window.location.href = target
  } catch (e) {
    window.location.href = target
  }
}

const nodesById = computed(() => Object.fromEntries(vfNodes.value.map(n => [n.id, n])))
const isRunActive = computed(() => run.id && !TERMINAL_RUN.includes(run.status))
const showGuide = computed(() => ready.value && !authError.value && !bootError.value
  && vfNodes.value.length === 0)

// ---------------- 映射：API 文档 <-> vue-flow ----------------
function toVfNode(gn) {
  const d0 = def(gn.type)
  return {
    id: gn.id,
    type: 'card',
    position: { x: gn.position?.x ?? 0, y: gn.position?.y ?? 0 },
    data: {
      g: { type: gn.type,
           title: gn.data?.title || d0?.title || gn.type,
           params: { ...defaultParams(gn.type), ...(gn.data?.params || {}) } },
      def: d0,
      rt: { status: 'idle', progress: 0, error: '' },
    },
  }
}

function toApiNode(vn) {
  return {
    id: vn.id,
    type: vn.data.g.type,
    position: { x: vn.position.x, y: vn.position.y },
    data: { title: vn.data.g.title, params: cleanParams(vn.data.g.type, vn.data.g.params),
            status: 'idle' },
  }
}

function cleanParams(type, p) {
  // required 字段必须保留（空串合法）；非必填的空串/null 丢弃，避免违反 number/enum 约束
  const out = {}
  for (const s of PARAM_SPECS[type] || []) {
    const v = p?.[s.key]
    if (s.required) out[s.key] = (v === undefined || v === null) ? '' : v
    else if (v !== '' && v !== undefined && v !== null) out[s.key] = v
  }
  return out
}

const toVfEdge = e => ({ id: e.id, source: e.source, target: e.target,
                         sourceHandle: e.source_port, targetHandle: e.target_port,
                         type: 'smoothstep' })
const toApiEdge = e => ({ id: e.id, source: e.source, source_port: e.sourceHandle,
                          target: e.target, target_port: e.targetHandle })

function graphDoc() {
  return { version: graphMeta.version, title: graphMeta.title, project_id: '',
           nodes: vfNodes.value.map(toApiNode), edges: vfEdges.value.map(toApiEdge),
           viewport: { ...graphMeta.viewport } }
}

function applyServerGraph(g) {
  graphMeta.id = g.id
  graphMeta.title = g.title || '未命名画布'
  graphMeta.version = g.version || 1
  graphMeta.viewport = g.viewport || { x: 0, y: 0, zoom: 1 }
  vfNodes.value = (g.nodes || []).map(toVfNode)
  vfEdges.value = (g.edges || []).map(toVfEdge)
  selection.node = null
  dirty.value = false
  nextTick(() => fitView({ padding: 0.2, maxZoom: 1.2 }))
}

// ---------------- 保存（2s 防抖自动保存；首次保存自动建图） ----------------
function touch() {
  dirty.value = true
  clearTimeout(saveTimer)
  saveTimer = setTimeout(persist, 2000)
}

async function persist() {
  clearTimeout(saveTimer)
  if (saving.value || !ready.value) return
  saving.value = true
  try {
    if (!graphMeta.id) {
      const res = await api.createGraph(graphDoc())
      graphMeta.id = res.graph.id
      graphMeta.version = res.graph.version
      dirty.value = false
      rememberLastGraph(graphMeta.id)
    } else {
      const res = await api.saveGraph(graphMeta.id, graphDoc())
      graphMeta.version = res.graph.version
      dirty.value = false
      rememberLastGraph(graphMeta.id)
    }
  } catch (e) {
    if (e.status === 409 && e.graph) {
      applyServerGraph(e.graph)
      toast({ type: 'warn', text: '版本冲突：已改用服务器上的最新画布（本页未保存的修改被覆盖）' })
    } else {
      toast({ type: 'bad', text: '保存失败：' + e.message })
      scheduleRetrySave()
    }
  } finally {
    saving.value = false
  }
}

function scheduleRetrySave() {
  clearTimeout(saveTimer)
  saveTimer = setTimeout(persist, 5000)
}

function exportGraph() {
  try {
    const blob = new Blob([JSON.stringify(graphDoc(), null, 2)], { type: 'application/json' })
    const a = document.createElement('a')
    a.href = URL.createObjectURL(blob)
    a.download = (graphMeta.title || 'canvas') + '.json'
    a.click()
    setTimeout(() => URL.revokeObjectURL(a.href), 1000)
  } catch (e) {
    toast({ type: 'bad', text: '导出失败：' + (e.message || e) })
  }
}

function openHelp() {
  window.open('https://bigbut.us.ci', '_blank', 'noopener')
}

// ---------------- undo / redo（快照式，输入类操作 800ms 合并） ----------------
function snapshotDoc() {
  return JSON.stringify({ title: graphMeta.title,
                          nodes: vfNodes.value.map(toApiNode),
                          edges: vfEdges.value.map(toApiEdge) })
}

let lastPush = { label: '', ts: 0 }
function pushHistory(label) {
  const now = Date.now()
  if (label && label === lastPush.label && now - lastPush.ts < 800 && undoStack.value.length) {
    lastPush.ts = now
    return
  }
  undoStack.value.push(snapshotDoc())
  if (undoStack.value.length > 60) undoStack.value.shift()
  redoStack.value = []
  lastPush = { label: label || '', ts: now }
}

function restoreDoc(doc) {
  graphMeta.title = doc.title
  vfNodes.value = doc.nodes.map(toVfNode)
  vfEdges.value = doc.edges.map(toVfEdge)
  selection.node = null
  dirty.value = true
  touch()
}

function undo() {
  if (!undoStack.value.length) return
  redoStack.value.push(snapshotDoc())
  restoreDoc(JSON.parse(undoStack.value.pop()))
  lastPush = { label: '', ts: 0 }
}

function redo() {
  if (!redoStack.value.length) return
  undoStack.value.push(snapshotDoc())
  restoreDoc(JSON.parse(redoStack.value.pop()))
  lastPush = { label: '', ts: 0 }
}

// ---------------- 画布编辑 ----------------
function addNode(type) {
  addNodeAt(type, null)
}

// 就地添加：pos 为 flow 坐标（右键菜单传入鼠标处）；缺省随机落点（节点库路径不变）。
function addNodeAt(type, pos) {
  pushHistory('add:' + type)
  const d0 = def(type)
  vfNodes.value.push({
    id: rid('node'),
    type: 'card',
    position: pos ? { x: pos.x, y: pos.y }
                  : { x: 140 + Math.random() * 180, y: 90 + Math.random() * 160 },
    data: { g: { type, title: d0?.title || type, params: defaultParams(type) },
            def: d0, rt: { status: 'idle', progress: 0, error: '' } },
  })
  touch()   // 必须走 touch()：只置 dirty 不会启动防抖保存定时器（与 onParamCommit 同类）
}

// 空画布引导「加载示例」：按注册表端口类型搭一条合法小流水线（文本→图像 / 文本→音频）。
function loadSample() {
  if (!ready.value || vfNodes.value.length) return
  const mk = (type, x, y, params) => {
    const d0 = def(type)
    return { id: rid('node'), type: 'card', position: { x, y },
             data: { g: { type, title: d0?.title || type,
                          params: { ...defaultParams(type), ...params } },
                     def: d0, rt: { status: 'idle', progress: 0, error: '' } } }
  }
  const text = mk('text', 40, 120, { prompt: '夜色下的老街，霓虹灯在雨里晕开，主角推开酒馆的门。' })
  const image = mk('image', 320, 20, {})
  const audio = mk('audio', 320, 260, {})
  // 端口 id 以注册表为准（out/prompt/text），类型不匹配会被 canConnect 拒绝
  const edges = [
    { id: rid('edge'), source: text.id, source_port: 'out',
      target: image.id, target_port: 'prompt' },
    { id: rid('edge'), source: text.id, source_port: 'out',
      target: audio.id, target_port: 'text' },
  ].map(toVfEdge)
  pushHistory('sample')
  vfNodes.value.push(text, image, audio)
  vfEdges.value.push(...edges)
  touch()
  nextTick(() => fitView({ padding: 0.25, maxZoom: 1.2 }))
}

onConnect(conn => {
  if (import.meta.env.DEV) (window.__v6b ||= {}).lastConn = { ...conn }  // 自测诊断（dev-only）
  if (!canConnect(nodesById.value, conn)) {
    toast({ type: 'bad', text: '端口类型不匹配，无法连接' })
    return
  }
  const dup = vfEdges.value.some(e => e.source === conn.source && e.target === conn.target
    && e.sourceHandle === conn.sourceHandle && e.targetHandle === conn.targetHandle)
  if (dup) return
  pushHistory('connect')
  vfEdges.value.push(toVfEdge({ id: rid('edge'), source: conn.source,
                                source_port: conn.sourceHandle, target: conn.target,
                                target_port: conn.targetHandle }))
  touch()   // 连线也必须自动保存（此前只置 dirty，边永远不会落盘）
})

onMoveEnd(ev => {
  const t = ev.flowTransform || ev.viewport
  graphMeta.viewport = { x: t.x, y: t.y, zoom: t.zoom }
  touch()
})

function deleteSelection() {
  // 选中态以 vue-flow store 为准（v-model 数组不回写 selection 字段）
  const selN = getSelectedNodes.value
  const selE = getSelectedEdges.value
  if (!selN.length && !selE.length) return
  pushHistory('delete')
  if (selE.length) removeEdges(selE)
  if (selN.length) removeNodes(selN, true)   // true：同时删除相连的边
  selection.node = null
  touch()   // 删除同样要自动保存（与 addNode/onConnect 同类）
}

// ---------------- 右键菜单 ----------------
// 事件载荷：pane=原生 MouseEvent；node/edge={ event, node|edge }（vue-flow 扩展钩子）。
// 一律 preventDefault 掉浏览器默认菜单；只收右键事件，不碰左键选择/拖拽/连线。
function openCanvasMenu(ev) {
  const e = ev?.sourceEvent ?? ev
  e?.preventDefault?.()
  const flow = typeof screenToFlowCoordinate === 'function'
    ? screenToFlowCoordinate({ x: e?.clientX ?? 0, y: e?.clientY ?? 0 })
    : null
  ctx.openCanvas(e, flow)
}

function openNodeMenu(payload) {
  const e = payload?.event?.sourceEvent ?? payload?.event
  e?.preventDefault?.()
  ctx.openNode(e, payload?.node ?? null)
}

function openEdgeMenu(payload) {
  const e = payload?.event?.sourceEvent ?? payload?.event
  e?.preventDefault?.()
  ctx.openEdge(e, payload?.edge ?? null)
}

function onCtxAdd(type) {
  const flow = ctx.state.flow
  ctx.close()
  addNodeAt(type, flow ? { x: flow.x, y: flow.y } : null)
}

function onCtxFit() {
  ctx.close()
  fitView({ padding: 0.2, maxZoom: 1.2 })
}

function onCtxZoomReset() {
  ctx.close()
  if (typeof setViewport === 'function') setViewport({ x: 0, y: 0, zoom: 1 })
}

function onCtxDelete() {
  const node = ctx.state.node
  const edge = ctx.state.edge
  ctx.close()
  if (node) {
    pushHistory('delete')
    removeNodes([node], true)   // true：同时删除相连的边
    selection.node = null
    touch()
  } else if (edge) {
    pushHistory('delete')
    removeEdges([edge])
    touch()
  }
}

function onCtxCopy() {
  const src = ctx.state.node
  ctx.close()
  if (!src?.data?.g) return
  pushHistory('copy')
  vfNodes.value.push({
    id: rid('node'),
    type: 'card',
    position: { x: (src.position?.x ?? 0) + 26, y: (src.position?.y ?? 0) + 26 },
    data: { g: { type: src.data.g.type,
                 title: (src.data.g.title || '') + ' 副本',
                 params: { ...(src.data.g.params || {}) } },
            def: src.data.def, rt: { status: 'idle', progress: 0, error: '' } },
  })
  touch()
}

function onCtxRun() {
  const nodeId = ctx.state.node?.id
  ctx.close()
  if (nodeId) startRun([nodeId])
}

// 选中变化：store 计算属性驱动（含框选/单选/取消）；选中节点时右侧自动切到「属性」页签。
watch([getSelectedNodes, getSelectedEdges], () => {
  const selN = getSelectedNodes.value
  const selE = getSelectedEdges.value
  selection.node = selN.length === 1 ? selN[0] : null
  selection.count = selN.length + selE.length
  if (selection.node) sideTab.value = 'props'
})

function onParamCommit({ key, value }) {
  const n = selection.node
  if (!n) return
  pushHistory('param:' + key)
  if (key === '__title') n.data.g.title = value
  else n.data.g.params[key] = value
  touch()   // 必须走 touch()：只置 dirty 不会启动防抖保存定时器（E2E 回归）
}

// ---------------- 运行 ----------------
function addAsset(aid, kind, node_id) {
  if (assets.value.some(a => a.asset_id === aid)) return
  assets.value.unshift({ asset_id: aid, kind: kind === 'asset' ? 'asset' : kind,
                         node_id, ts: new Date().toLocaleTimeString() })
}

function onRunEvent(name, d) {
  const vf = d.node_id ? vfNodes.value.find(n => n.id === d.node_id) : null
  if (name === 'run.started') run.status = 'running'
  else if (name === 'node.started') {
    run.status = 'running'
    if (vf) { vf.data.rt.status = 'running'; vf.data.rt.progress = 0; vf.data.rt.error = '' }
  } else if (name === 'node.progress') {
    if (vf) vf.data.rt.progress = d.progress || 0
  } else if (name === 'node.succeeded') {
    if (vf) {
      vf.data.rt.status = 'succeeded'
      vf.data.rt.progress = 100
      if (d.extra && typeof d.extra.text === 'string') vf.data.rt.text = d.extra.text
    }
    for (const aid of d.asset_ids || []) addAsset(aid, vf?.data.g.type || 'asset', d.node_id)
  } else if (name === 'node.failed') {
    if (vf) { vf.data.rt.status = 'failed'; vf.data.rt.error = d.message || '' }
    lastError.value = (vf ? vf.data.g.title + '：' : '') + (d.message || '节点失败')
  } else if (name === 'node.cancelled') {
    if (vf) vf.data.rt.status = 'cancelled'
  } else if (name === 'run.succeeded') {
    run.status = 'succeeded'
    run.chargedTotal = d.charged_total || 0
    toast({ type: 'ok', text: '运行完成：应扣 %d 分（%s）'
      .replace('%d', run.chargedTotal)
      .replace('%s', run.mode === 'charged' ? '实扣' : 'dry-run 未实扣') })
  } else if (name === 'run.failed') {
    run.status = 'failed'
    lastError.value = d.message || '运行失败'
    applyTerminalCharge(d)
    toast({ type: 'bad', text: '运行失败：' + (d.message || '') })
  } else if (name === 'run.cancelled') {
    run.status = 'cancelled'
    applyTerminalCharge(d)
    toast({ type: 'warn', text: '运行已取消' })
  }
}

// wave-2 起三个终态事件（run.succeeded/failed/cancelled）均直接携带 charged_total，
// 正常路径直接读取、不再发补偿请求；仅当事件缺该字段（旧运行经 Last-Event-ID 重放）
// 时才回退到一次性 GET /api/canvas/runs/{id}。字段按可选处理（0/缺省 → 不展示）。
function applyTerminalCharge(d) {
  if (d.charged_total !== undefined && d.charged_total !== null) {
    run.chargedTotal = d.charged_total || 0
    run.partial = run.chargedTotal > 0
  } else {
    fetchPartialCharge()
  }
}

// 旧运行重放兜底：终态事件缺 charged_total 时，运行对象（GET /api/canvas/runs/{id}）
// 始终携带且在发终态事件前已写入，取回用于「部分计费」展示；取不到就维持 0、不展示。
async function fetchPartialCharge() {
  const runId = run.id
  if (!runId) return
  try {
    const r = await api.getRun(runId)
    if (run.id !== runId) return   // 等待期间已切到新运行，丢弃过期结果
    run.chargedTotal = r.charged_total || 0
    run.partial = run.chargedTotal > 0
  } catch { /* 静默：部分计费属增强展示 */ }
}

async function startRun(nodeIds = null) {
  if (isRunActive.value) return
  // 运行前 readiness 提示（B2-D D1 首发亮点接缝）：体检摘要非「正常」时提醒一次。
  // 示例数据不阻塞运行 —— 接入真实 live 检测后此处替换为真实 env/check 门控。
  const s = envSummary.value
  if (s && s.state === 'ok' && s.worst && s.worst !== 'ok') {
    toast({ type: 'warn', text: '运行前提示（示例数据）：本地环境体检总状态「'
      + (OVERALL_TEXT[s.worst] || s.worst) + '」，详见右上角体检抽屉' })
  }
  lastError.value = ''
  await persist()          // 先落盘，服务端按已保存图运行
  if (!graphMeta.id) { toast({ type: 'bad', text: '画布为空' }); return }
  try {
    const selN = getSelectedNodes.value
    const ids = nodeIds || (selN.length ? selN.map(n => n.id) : null)
    const res = await api.runGraph(graphMeta.id, ids)
    run.id = res.run_id
    run.status = 'queued'
    run.mode = res.billing_mode
    run.estimate = res.estimate
    run.chargedTotal = 0
    run.partial = false
    es = openRunStream(res.run_id, { onEvent: onRunEvent })
    toast({ type: 'ok', text: '运行已启动（预估 %d 分 · %s）'
      .replace('%d', res.estimate)
      .replace('%s', res.billing_mode === 'charged' ? '实扣' : 'dry-run') })
  } catch (e) {
    if (e.error_code === 'run_already_active' && e.run_id) {
      run.id = e.run_id
      run.status = 'running'
      // 重连到仍在进行的运行（如刷新前启动）：清掉本地残留的上一run计费展示，
      // 避免错挂；终端事件的 charged_total 会随后回填（wave-2 起事件自带）。
      // mode 不清：409 载荷只带 run_id、SSE 事件不带 billing_mode，而 billing_mode
      // 由服务进程环境（V6B_BILLING_CONFIRMED）决定、进程内全局一致，保留旧值更稳。
      run.chargedTotal = 0
      run.partial = false
      run.estimate = null
      es = openRunStream(e.run_id, { onEvent: onRunEvent })
    } else {
      toast({ type: 'bad', text: '启动失败：' + e.message })
    }
  }
}

async function cancelRun() {
  if (!run.id) return
  try { await api.cancelRun(run.id) } catch (e) { toast({ type: 'bad', text: e.message }) }
}

// ---------------- 估价（防抖 800ms） ----------------
watch(vfNodes, () => {
  clearTimeout(estTimer)
  estTimer = setTimeout(async () => {
    if (!vfNodes.value.length) { estimate.value = null; return }
    try {
      const res = await api.estimatePost(vfNodes.value.map(toApiNode))
      estimate.value = res.estimate
      balance.value = res.balance ?? null
    } catch { /* 估价失败不打扰 */ }
  }, 800)
}, { deep: true })

// ---------------- 图列表 / 打开 / 删除 ----------------
async function openGraphList() {
  showOpen.value = true
  try {
    const res = await api.listGraphs(30)
    graphList.value = res.graphs || []
  } catch (e) { toast({ type: 'bad', text: e.message }) }
}

async function openGraph(id) {
  try {
    const res = await api.getGraph(id)
    applyServerGraph(res.graph)
    rememberLastGraph(res.graph.id || id)
    showOpen.value = false
  } catch (e) { toast({ type: 'bad', text: e.message }) }
}

// ---------------- 七步导入（单向桥接 v1） ----------------
// 弹层内完成项目/集/步骤选择与预览；确认后在此落图（与「打开」同管线：applyServerGraph）。
function onSevenImported(res) {
  showSevenImport.value = false
  applyServerGraph(res.graph)
  rememberLastGraph(res.graph.id)
  const n = (res.graph.nodes || []).length
  const m = (res.graph.edges || []).length
  toast({ type: 'ok', text: '已导入七步快照（' + n + ' 节点 / ' + m + ' 边）' })
}

// ---------------- 最近画布记忆（localStorage 单键） ----------------
function rememberLastGraph(id) {
  try { if (id) localStorage.setItem(LAST_GRAPH_KEY, id) } catch { /* 隐私模式等忽略 */ }
}

function forgetLastGraph() {
  try { localStorage.removeItem(LAST_GRAPH_KEY) } catch { /* 忽略 */ }
}

// 启动恢复：有记忆键则拉取该图并加载；404/网络错误静默清键、空画布起步；
// 其他错误（如 401/500）保留键并提示，不覆盖「打开」流程，也不影响 409 冲突恢复路径。
async function restoreLastGraph() {
  let id = ''
  try { id = localStorage.getItem(LAST_GRAPH_KEY) || '' } catch { return }
  if (!id || graphMeta.id) return
  try {
    const res = await api.getGraph(id)
    applyServerGraph(res.graph)
    toast({ type: 'ok', text: '已恢复上次画布' })
  } catch (e) {
    if (e.status === 404 || !e.status) forgetLastGraph()
    else toast({ type: 'bad', text: '恢复上次画布失败：' + e.message })
  }
}

async function removeGraph(id) {
  if (!confirm('删除该画布？（有关联运行记录时将移入回收站）')) return
  try {
    await api.deleteGraph(id)
    graphList.value = graphList.value.filter(g => g.id !== id)
    if (id === graphMeta.id) newCanvas()
  } catch (e) { toast({ type: 'bad', text: e.message }) }
}

function newCanvas() {
  graphMeta.id = ''
  forgetLastGraph()   // 显式新建后不再自动恢复旧图（下次保存成功会重新记录）
  graphMeta.title = '未命名画布'
  graphMeta.version = 0
  graphMeta.viewport = { x: 0, y: 0, zoom: 1 }
  vfNodes.value = []
  vfEdges.value = []
  assets.value = []
  run.id = ''; run.status = ''; run.chargedTotal = 0; run.partial = false
  lastError.value = ''
  undoStack.value = []; redoStack.value = []
  selection.node = null
  dirty.value = false
}

// ---------------- 提示 / 键盘 / 生命周期 ----------------
function toast(t) {
  const item = { ...t, id: Date.now() + Math.random() }
  toasts.value.push(item)
  setTimeout(() => { toasts.value = toasts.value.filter(x => x.id !== item.id) }, 4500)
}

function onKeydown(ev) {
  const tag = (ev.target?.tagName || '').toLowerCase()
  const typing = tag === 'input' || tag === 'textarea' || tag === 'select'
  if (ev.key === 'Escape' && ctx.state.open) {
    ev.preventDefault()
    ctx.close()
    return
  }
  if (ev.key === 'Escape' && envDrawer.value) {
    envDrawer.value = false
    return
  }
  if ((ev.key === 'Delete' || ev.key === 'Backspace') && !typing) {
    ev.preventDefault()
    deleteSelection()
  } else if ((ev.ctrlKey || ev.metaKey) && !ev.shiftKey && ev.key.toLowerCase() === 'z') {
    ev.preventDefault(); undo()
  } else if ((ev.ctrlKey || ev.metaKey) && (ev.shiftKey && ev.key.toLowerCase() === 'z'
             || ev.key.toLowerCase() === 'y')) {
    ev.preventDefault(); redo()
  }
}

function onBeforeUnload(ev) {
  if (dirty.value) { ev.preventDefault(); ev.returnValue = '' }
}

// 右键菜单全局关闭器：菜单外任意 mousedown（含左键选择/拖拽起手）即关闭。
// 菜单根节点 @mousedown.stop，因此点菜单项不会先触发本关闭器。
function onGlobalMousedown() {
  if (ctx.state.open) ctx.close()
}

onMounted(async () => {
  window.addEventListener('keydown', onKeydown)
  window.addEventListener('beforeunload', onBeforeUnload)
  window.addEventListener('mousedown', onGlobalMousedown)
  if (import.meta.env.DEV) {
    // 自测句柄（仅 dev 构建，prod 树摇掉）
    window.__v6b = { getSelectedNodes, getSelectedEdges, vfNodes, vfEdges,
                     selection, graphMeta, run, assets }
  }
  try {
    await loadRegistry()
    ready.value = true
    await restoreLastGraph()   // 自身已捕获全部错误，不会触发下方 bootError
  } catch (e) {
    if (e.status === 401) authError.value = true
    else bootError.value = e.message
  }
})

onBeforeUnmount(() => {
  window.removeEventListener('keydown', onKeydown)
  window.removeEventListener('beforeunload', onBeforeUnload)
  window.removeEventListener('mousedown', onGlobalMousedown)
  if (es) es.close()
  clearTimeout(saveTimer)
  clearTimeout(estTimer)
})
</script>

<template>
  <div class="app" :class="{ 'desktop-shell': DESKTOP_BUILD }">
    <DesktopTitlebar v-if="DESKTOP_BUILD" :version="appVersion" :title="graphMeta.title"
                     :side-visible="showSide" :library-visible="showLibrary"
                     @new-canvas="newCanvas" @open="openGraphList" @save="persist"
                     @import-seven="showSevenImport = true" @return-v6="goV6"
                     @export="exportGraph" @help="openHelp"
                     @toggle-side="showSide = !showSide"
                     @toggle-library="showLibrary = !showLibrary" />
    <CloudLoginGate v-if="showCloudGate" @done="showCloudGate = false" />
    <!-- 顶部项目栏：项目名 / 保存状态 / 编辑 / 运行 / 环境体检徽标 -->
    <header class="topbar">
      <span class="brand"><i class="brand-dot"></i>V6-B 画布</span>
      <input class="title-input" v-model="graphMeta.title" maxlength="120"
             @change="() => { pushHistory('title'); touch() }" :disabled="!ready" />
      <span class="chip" :class="{ ok: !dirty && graphMeta.id, warn: dirty }">
        {{ saving ? '保存中…' : dirty ? '未保存' : graphMeta.id ? '已保存 v' + graphMeta.version : '未创建' }}
      </span>
      <span class="tb-sep"></span>
      <button class="tb-btn" @click="undo" :disabled="!undoStack.length" title="Ctrl+Z">↶ 撤销</button>
      <button class="tb-btn" @click="redo" :disabled="!redoStack.length" title="Ctrl+Shift+Z">↷ 重做</button>
      <button class="tb-btn" @click="newCanvas">新建</button>
      <button class="tb-btn" @click="openGraphList">打开</button>
      <button class="tb-btn" @click="showSevenImport = true">导入七步项目</button>
      <button class="tb-btn" @click="goV6">返回 V6</button>
      <button class="tb-btn primary" v-if="!isRunActive" @click="startRun" :disabled="!ready">▶ 运行</button>
      <button class="tb-btn danger" v-else @click="cancelRun">■ 取消</button>
      <a class="tb-btn site-link" href="https://bigbut.us.ci" target="_blank"
         rel="noopener" title="BIGBUT V6 官网 / 在线版">官网 bigbut.us.ci ↗</a>
      <button class="env-badge" :class="envBadge.cls" :title="'本地环境体检（示例数据）——' + envBadge.text"
              @click="envDrawer = !envDrawer">
        <i class="env-dot"></i>{{ envBadge.text }}<span class="env-caret">▾</span>
      </button>
      <span class="spacer"></span>
    </header>

    <div class="main">
      <NodeLibrary v-show="showLibrary" :ready="ready" @add="addNode" />

      <div class="canvas-wrap">
        <div v-if="authError" class="modal-mask">
          <div class="modal" style="text-align:center">
            <h3>请先登录</h3>
            <p style="color:var(--ink-dim)">画布使用 V6 账号会话。请先在开发服务登录，再回到本页。</p>
            <a :href="loginUrl" target="_blank">
              <button class="primary">打开登录页</button>
            </a>
          </div>
        </div>
        <div v-else-if="bootError" class="modal-mask">
          <div class="modal"><h3>加载失败</h3><p style="color:var(--bad)">{{ bootError }}</p></div>
        </div>
        <VueFlow v-if="ready" :id="FLOW_ID" v-model:nodes="vfNodes" v-model:edges="vfEdges"
                 :delete-key-code="null" :min-zoom="0.2" :max-zoom="4"
                 @node-drag-stop="touch"
                 @pane-context-menu="openCanvasMenu"
                 @node-context-menu="openNodeMenu"
                 @edge-context-menu="openEdgeMenu"
                 @move-start="ctx.close">
          <Background :gap="18" />
          <Controls position="bottom-left" />
          <MiniMap position="bottom-right" pannable zoomable />
          <template #node-card="cardProps">
            <NodeCard :node="cardProps" />
          </template>
        </VueFlow>

        <!-- 空画布引导：点击左侧节点开始 / 加载示例 -->
        <div v-if="showGuide" class="guide">
          <div class="guide-card">
            <div class="guide-ico">🕸️</div>
            <h3>从一张空白画布开始</h3>
            <p>点击左侧<b>节点库</b>添加节点，拖拽端口连线搭建工作流。</p>
            <button class="primary" @click="loadSample">加载示例</button>
            <div class="guide-hint">滚轮缩放 · 空白处拖拽平移 · Del 删除选中 · 右键菜单</div>
          </div>
        </div>

        <!-- 右键菜单：空白画布=添加节点+视图操作；节点=运行/复制/删除；边=删除 -->
        <CanvasContextMenu v-if="ctx.state.open" :x="ctx.state.x" :y="ctx.state.y"
                           :kind="ctx.state.kind"
                           :node-title="ctx.state.node?.data?.g?.title || ''"
                           @add="onCtxAdd" @fit="onCtxFit" @zoom-reset="onCtxZoomReset"
                           @delete="onCtxDelete" @copy="onCtxCopy" @run="onCtxRun" />
      </div>

      <div class="side" v-show="showSide">
        <div class="tabs">
          <button :class="{ active: sideTab === 'props' }" @click="sideTab = 'props'">属性</button>
          <button :class="{ active: sideTab === 'assets' }" @click="sideTab = 'assets'">
            资产（{{ assets.length }}）
          </button>
        </div>
        <div class="pane">
          <InspectorPanel v-show="sideTab === 'props'" :node="selection.node"
                          @param-commit="onParamCommit" @delete-node="deleteSelection"
                          @run-node="id => startRun([id])" />
          <AssetsPanel v-show="sideTab === 'assets'" :assets="assets" @toast="toast" />
        </div>
      </div>
    </div>

    <!-- 底部状态条：运行状态 / 计费 / 错误 / 估价，不打断画布 -->
    <StatusBar :run="run" :estimate="estimate" :balance="balance" :last-error="lastError"
               @cancel="cancelRun" />

    <!-- 环境体检抽屉：由右上角徽标展开；卡片本体保持 B2-D D1 组件不变 -->
    <div v-show="envDrawer" class="drawer-mask" @click.self="envDrawer = false">
      <aside class="drawer">
        <header class="drawer-head">
          <span>本地环境体检</span>
          <button class="tb-btn" @click="envDrawer = false">✕</button>
        </header>
        <div class="drawer-body">
          <EnvCheckCard v-if="ready" :graph-id="graphMeta.id" @summary="onEnvSummary" />
        </div>
      </aside>
    </div>

    <div v-if="showOpen" class="modal-mask" @click.self="showOpen = false">
      <div class="modal">
        <h3>打开画布</h3>
        <div v-if="!graphList.length" class="empty">还没有画布。</div>
        <div v-for="g in graphList" :key="g.id" class="graph-row">
          <div class="gt" @click="openGraph(g.id)" style="cursor:pointer">
            <div class="t">{{ g.title || '（未命名）' }}</div>
            <div class="s">{{ g.node_count }} 节点 · v{{ g.version }} · {{ g.updated_at }}</div>
          </div>
          <button @click="removeGraph(g.id)">删</button>
        </div>
      </div>
    </div>

    <!-- 七步项目导入（单向桥接 v1）：选择/预览在弹层内完成，落图走 applyServerGraph；
         七步页「画布视图」入口带 project_id/episode_no 时在此预选对应项目/集 -->
    <SevenImportModal v-if="showSevenImport"
                      :initial-project-id="sevenCtx?.projectId || ''"
                      :initial-episode-no="sevenCtx?.episodeNo ?? null"
                      @close="showSevenImport = false"
                      @imported="onSevenImported" @toast="toast" />

    <div class="toasts">
      <div v-for="t in toasts" :key="t.id" class="toast" :class="t.type">{{ t.text }}</div>
    </div>
  </div>
</template>
/* 桌面壳：自定义标题栏在 App 顶部；抽屉从标题栏下方开始，不再与窗口控件重叠。 */
.desktop-shell .drawer { top: 40px; }
.desktop-shell .drawer-mask { top: 40px; }

