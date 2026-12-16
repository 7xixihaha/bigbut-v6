// 本地环境体检 —— 真实检测（live）聚合层（B2-D）。
// 数据来源：仅 GET /api/desktop/env/report/live（需后端同时开启
// V6B_DESKTOP_ENV=1 与 V6B_DESKTOP_LIVE=1，任一未开 → 404）。
// 语义：示例基线（固定示例工作流）× 本机真实环境的只读分析报告（probe-only）；
// 示例基线 ≠ 当前机器能力的完整结论，≠ 当前画布（当前画布检测见 canvasCheck.js）。
// 本模块零真实探测请求 —— ComfyUI 侧数据全部由后端只读采集后统一下发。
// 状态映射与 envReport.js 的合成报告聚合保持同构，便于上层 UI 直接复用。

import { ENV_FIXTURES, readinessOf, missingCounts, worstOverall } from './envReport'

export const LIVE_ENDPOINT = '/api/desktop/env/report/live'

// 内部：带统一状态映射的 live 请求。
// 404 → { notEnabled:true }（flag 未开）；401 → { authNeeded:true }；
// 429 → { busy:true, message }（后端已有真实检测在跑）；
// 其他非 2xx 抛 Error（message 取响应体 message）；2xx → { data, cache }。
// cache 取响应头 X-V6B-Live-Cache（'hit' | 'miss'，缺省空串）。
async function liveRequest(url) {
  const res = await fetch(url, { credentials: 'same-origin' })
  if (res.status === 404) return { notEnabled: true }
  if (res.status === 401) return { authNeeded: true }
  if (res.status === 429) {
    const data = await res.json().catch(() => ({}))
    return { busy: true, message: data.message || '已有真实检测正在进行，请稍后重试' }
  }
  const data = await res.json().catch(() => ({}))
  if (!res.ok) {
    const e = new Error(data.message || ('HTTP ' + res.status))
    e.status = res.status
    throw e
  }
  return { data, cache: res.headers.get('X-V6B-Live-Cache') || '' }
}

// 拉取单条基线的 live 报告。workflow 传基线 key（示例工作流）；
// 空串/null 表示无参数请求（返回真实本机报告）。
// 成功 → { report, cache }；未启用/未登录/并发忙 → 对应状态对象（见 liveRequest）。
export async function fetchLiveReport(workflow) {
  const url = workflow
    ? LIVE_ENDPOINT + '?workflow=' + encodeURIComponent(workflow)
    : LIVE_ENDPOINT
  const r = await liveRequest(url)
  if (r.notEnabled || r.authNeeded || r.busy) return r
  return { report: r.data, cache: r.cache }
}

// 聚合全部示例基线（后端 ?summary=1 一次返回 5 条，items 按 fixture key 排序）。
// 返回与 envReport.fetchEnvSummary 完全同构的摘要对象：
// { state:'ok', worst, runnable, total,
//   items:[{fixture,label,report,cache,readiness,missing}], cache }
// label 一律按 fixture key 查前端白名单 ENV_FIXTURES（不按后端返回下标对位）；
// item.cache 优先后端 item 内嵌值，缺省回落到响应级 X-V6B-Live-Cache；
// 顶层 cache：任一场景命中 ≤60s 缓存即 'hit'，否则 'miss'。
export async function fetchLiveSummary() {
  const r = await liveRequest(LIVE_ENDPOINT + '?summary=1')
  if (r.notEnabled || r.authNeeded || r.busy) return r
  const raw = Array.isArray(r.data?.items) ? r.data.items : []
  const labelOf = key => (ENV_FIXTURES.find(f => f.key === key) || {}).label || key
  const items = raw.map(it => {
    const report = it?.report || {}
    return {
      fixture: it?.fixture,
      label: labelOf(it?.fixture),
      report,
      cache: it?.cache || r.cache || '',
      readiness: readinessOf(report),
      missing: missingCounts(report),
    }
  })
  return {
    state: 'ok',
    worst: worstOverall(items.map(it => it.report)),
    runnable: items.filter(it => it.readiness.text === '可运行').length,
    total: items.length,
    items,
    cache: items.some(it => it.cache === 'hit') ? 'hit' : 'miss',
  }
}
