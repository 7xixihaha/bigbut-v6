// 本地环境体检（B2-D D1 首发亮点）前端聚合层。
// 数据来源：仅 GET /api/desktop/env/report/latest（合成 fixtures，响应头
// X-V6B-Synthetic-Data 标注数据源文件）；本模块零真实探测、零其他端点。
// 语义（A16 修正）：此处 N/M 统计的是「示例基线」——固定 5 条示例工作流在本机
// 环境下的检测结果；示例基线 ≠ 当前机器能力的完整结论，≠ 当前画布的可运行性
// （当前画布检测见 lib/canvasCheck.js + /api/canvas/graphs/{id}/env-check）。
// 基线白名单与后端 desktop_routes.FIXTURES 一一对应（新增基线需两端同步）。

export const ENV_FIXTURES = [
  { key: 'missing_node', label: '示例基线·缺失节点' },
  { key: 'all_ok', label: '示例基线·全部正常' },
  { key: 'missing_model', label: '示例基线·缺失模型' },
  { key: 'api_unreachable', label: '示例基线·ComfyUI 不可达' },
  { key: 'unknown_dynamic', label: '示例基线·动态节点无法判断' },
]
export const DEFAULT_FIXTURE = 'missing_node'

export const OVERALL_TEXT = { ok: '正常', warning: '警告', missing: '存在缺失',
                              blocked: '受阻', unknown: '无法判断' }

// 就绪度徽标（readiness）：报告 overall → 徽标文案/配色。
// 语义对齐 DESKTOP_ENV.md §四判定表：missing / blocked / unknown 一律不判「可运行」。
export function readinessOf(report) {
  const o = report?.overall
  if (o === 'ok') return { cls: 'ok', text: '可运行' }
  if (o === 'missing') {
    const nodes = report?.nodes?.missing?.length || 0
    return nodes > 0 ? { cls: 'bad', text: '缺节点' } : { cls: 'bad', text: '缺模型' }
  }
  if (o === 'blocked') return { cls: 'bad', text: '受阻' }
  if (o === 'warning') return { cls: 'warn', text: '警告' }
  return { cls: 'warn', text: '无法判断' }   // unknown / 异常值保守处理
}

// 单场景缺失统计：缺节点数 + 缺失模型/素材数（models 各目录 status=missing）。
export function missingCounts(report) {
  const nodes = report?.nodes?.missing?.length || 0
  let models = 0
  for (const entries of Object.values(report?.models || {})) {
    for (const v of Object.values(entries || {})) {
      if (v && v.status === 'missing') models++
    }
  }
  return { nodes, models }
}

// 总状态：多场景取最差（blocked > missing > warning > unknown > ok）。
const WORST_ORDER = { blocked: 0, missing: 1, warning: 2, unknown: 3, ok: 4 }
export function worstOverall(reports) {
  let worst = 'ok'
  for (const r of reports || []) {
    const o = r?.overall || 'unknown'
    if ((WORST_ORDER[o] ?? 3) < (WORST_ORDER[worst] ?? 3)) worst = o
  }
  return worst
}

// 拉取单个场景报告。404 → { notEnabled:true }（flag 关闭）；401 → { authNeeded:true }；
// 其他非 2xx 抛 Error（message 取响应体 message）。
export async function fetchFixtureReport(fixture) {
  const res = await fetch('/api/desktop/env/report/latest?fixture='
    + encodeURIComponent(fixture), { credentials: 'same-origin' })
  if (res.status === 404) return { notEnabled: true }
  if (res.status === 401) return { authNeeded: true }
  const data = await res.json().catch(() => ({}))
  if (!res.ok) {
    const e = new Error(data.message || ('HTTP ' + res.status))
    e.status = res.status
    throw e
  }
  return { report: data, synthetic: res.headers.get('X-V6B-Synthetic-Data') || '' }
}

// 聚合全部示例基线（并行）。返回：
// { state:'ok', worst, runnable, total, items:[{fixture,label,report,synthetic,readiness,missing}],
//   gpu, comfy, defaultMissing }
// runnable/total 只描述示例基线的通过数，≠ 当前机器能力、≠ 当前画布。
// flag 关闭/未登录 → { state:'notEnabled' | 'authNeeded' }；任一基线请求失败 → 抛错。
export async function fetchEnvSummary() {
  const rs = await Promise.all(ENV_FIXTURES.map(f => fetchFixtureReport(f.key)))
  if (rs.some(r => r.notEnabled)) return { state: 'notEnabled' }
  if (rs.some(r => r.authNeeded)) return { state: 'authNeeded' }
  const items = rs.map((r, i) => ({
    fixture: ENV_FIXTURES[i].key,
    label: ENV_FIXTURES[i].label,
    report: r.report,
    synthetic: r.synthetic,
    readiness: readinessOf(r.report),
    missing: missingCounts(r.report),
  }))
  const defItem = items.find(it => it.fixture === DEFAULT_FIXTURE) || items[0]
  const gpu = defItem.report?.gpu || {}
  const comfy = defItem.report?.comfy || {}
  return {
    state: 'ok',
    worst: worstOverall(items.map(it => it.report)),
    runnable: items.filter(it => it.readiness.text === '可运行').length,
    total: items.length,
    items,
    gpu,
    comfy,
    defaultMissing: defItem.missing,
    synthetic: defItem.synthetic,
  }
}

// GPU 摘要文案（仅描述报告内容，不做推断）。
export function gpuSummary(gpu) {
  if (!gpu || !Object.keys(gpu).length) return 'GPU：—'
  const dev = (gpu.devices || []).join('、')
  if (gpu.status === 'ok') return dev ? 'GPU：' + dev : 'GPU：可用'
  if (gpu.status === 'missing') return 'GPU：缺失'
  if (gpu.status === 'unknown') return 'GPU：状态未知'
  return 'GPU：' + (gpu.status || '—')
}

// ComfyUI 摘要文案。
export function comfySummary(comfy) {
  if (!comfy || !Object.keys(comfy).length) return 'ComfyUI：—'
  if (!comfy.reachable) return 'ComfyUI：不可访问'
  return 'ComfyUI：可访问 · ' + (comfy.systemStats?.system?.comfyui_version || '版本未知')
}
