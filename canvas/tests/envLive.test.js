// 真实检测（live）接缝测试（feat/v6b-env-live-b）：
// 1) envLive 单元：请求 URL（summary=1 / workflow=<场景> / 无参）与状态映射
//    （404→notEnabled、401→authNeeded、429→busy、非 2xx→抛错、200→report+cache），
//    以及 fetchLiveSummary 聚合（worst / runnable / label 按 fixture key 对齐 / cache 传导）；
// 2) EnvCheckCard live 接缝：默认仍走示例数据（fetchLiveSummary 零调用），
//    切 live 后状态机：成功复用场景表格 / 未启用 slim / 并发忙 / 出错重试 / loading 文案；
// 3) env-report 页 live 接缝：?source=live 直达、blocked 横幅渲染顶层 message、≤60s 缓存标注。
// 全部 mock / stub，不发任何真实网络请求。
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import EnvCheckCard from '../src/components/EnvCheckCard.vue'
import EnvReport from '../src-env/EnvReport.vue'
import {
  ENV_FIXTURES, readinessOf, missingCounts, worstOverall,
  fetchEnvSummary,
} from '../src/lib/envReport'
import { fetchLiveSummary } from '../src/lib/envLive'

// A16 B：本文件统一按「桌面构建 + 后端 live 开启」模拟能力门（canLive=true），
// 使 live 切换器可见；Web 构建行为（无切换器）在 envCheckList/canvasCheck 测试覆盖。

// ---- 合成（synthetic）摘要：与 envCheckList.test.js 同形状，供默认挂载 ----
const SYN_SUMMARY = {
  state: 'ok',
  worst: 'missing',
  runnable: 1,
  total: 5,
  synthetic: 'desktop_env/fixtures/01_all_ok.json',
  items: [
    { fixture: 'all_ok', label: '示例基线·全部正常',
      report: { comfy: { reachable: true }, gpu: { status: 'ok' }, nodes: { missing: [] }, models: {} },
      readiness: { cls: 'ok', text: '可运行' }, missing: { nodes: 0, models: 0 } },
    { fixture: 'missing_node', label: '示例基线·缺失节点',
      report: { comfy: { reachable: true }, nodes: { missing: [{ classType: 'KSampler' }] }, models: {} },
      readiness: { cls: 'bad', text: '缺节点' }, missing: { nodes: 1, models: 0 } },
    { fixture: 'missing_model', label: '示例基线·缺失模型',
      report: { comfy: { reachable: true }, nodes: { missing: [] },
                models: { checkpoints: { 'sdxl.safetensors': { status: 'missing' } } } },
      readiness: { cls: 'bad', text: '缺模型' }, missing: { nodes: 0, models: 1 } },
    { fixture: 'api_unreachable', label: '示例基线·ComfyUI 不可达',
      report: { comfy: { reachable: false }, nodes: { missing: [] }, models: {} },
      readiness: { cls: 'bad', text: '受阻' }, missing: { nodes: 0, models: 0 } },
    { fixture: 'unknown_dynamic', label: '示例基线·动态节点无法判断',
      report: { comfy: { reachable: true }, nodes: { missing: [], unknown: [{ classType: 'Custom' }] }, models: {} },
      readiness: { cls: 'warn', text: '无法判断' }, missing: { nodes: 0, models: 0 } },
  ],
}

vi.mock('../src/lib/envReport', async (importOriginal) => {
  const mod = await importOriginal()
  return { ...mod, fetchEnvSummary: vi.fn(async () => SYN_SUMMARY) }
})

vi.mock('../src/lib/envCaps', () => ({
  DESKTOP_BUILD: true,
  fetchEnvCaps: vi.fn(async () => ({ env: true, live: true })),
}))

vi.mock('../src/lib/envLive', async (importOriginal) => {
  const mod = await importOriginal()
  return { ...mod, fetchLiveSummary: vi.fn() }
})

// ---- live 报告样本（§五 schema 同构；blocked 携带顶层 message）----
const LIVE_REPORTS = {
  all_ok: { overall: 'ok', comfy: { reachable: true, systemStats: { system: { comfyui_version: '0.3.10' } } },
            gpu: { status: 'ok', devices: ['NVIDIA RTX 4090'] }, nodes: { missing: [] }, models: {} },
  api_unreachable: { overall: 'blocked', message: 'ComfyUI API 不可达：连接被拒绝（127.0.0.1:8188）',
                     comfy: { reachable: false, reason: '连接被拒绝' }, nodes: { missing: [] }, models: {} },
  missing_model: { overall: 'missing', comfy: { reachable: true }, nodes: { missing: [] },
                   models: { checkpoints: { 'sdxl.safetensors': { status: 'missing' } } } },
  missing_node: { overall: 'missing', comfy: { reachable: true },
                  nodes: { missing: [{ classType: 'KSampler' }, { classType: 'VAELoader' }] }, models: {} },
  unknown_dynamic: { overall: 'unknown', comfy: { reachable: true },
                     nodes: { missing: [], unknown: [{ classType: 'Custom' }] }, models: {} },
}

// 后端 ?summary=1 原始 items（按 fixture key 排序；不含 label/readiness/missing）
const RAW_LIVE_ITEMS = ['all_ok', 'api_unreachable', 'missing_model', 'missing_node', 'unknown_dynamic']
  .map(key => ({ fixture: key, report: LIVE_REPORTS[key] }))

// 加工后的 live 摘要（fetchLiveSummary 成功输出形状），供组件接缝 mock 使用
function liveSummaryPayload() {
  const items = RAW_LIVE_ITEMS.map(it => ({
    fixture: it.fixture,
    label: ENV_FIXTURES.find(f => f.key === it.fixture).label,
    report: it.report,
    cache: it.fixture === 'api_unreachable' ? 'hit' : 'miss',
    readiness: readinessOf(it.report),
    missing: missingCounts(it.report),
  }))
  return {
    state: 'ok',
    worst: worstOverall(items.map(it => it.report)),
    runnable: items.filter(it => it.readiness.text === '可运行').length,
    total: items.length,
    items,
    cache: 'hit',
  }
}

// ===================================================================
describe('envLive 单元（stub fetch，真实聚合层）', () => {
  let fetchLiveReport, realFetchLiveSummary, LIVE_ENDPOINT
  beforeAll(async () => {
    // vi.mock 之后取真实实现（fetchLiveSummary 顶部导入为组件接缝 mock）
    const actual = await vi.importActual('../src/lib/envLive')
    fetchLiveReport = actual.fetchLiveReport
    realFetchLiveSummary = actual.fetchLiveSummary
    LIVE_ENDPOINT = actual.LIVE_ENDPOINT
  })

  const jsonRes = (body, over = {}) => ({
    status: 200, ok: true, json: async () => body,
    headers: { get: () => null }, ...over,
  })

  let fetchMock
  beforeEach(() => {
    fetchMock = vi.fn()
    vi.stubGlobal('fetch', fetchMock)
  })
  afterEach(() => { vi.unstubAllGlobals() })

  it('LIVE_ENDPOINT 常量为唯一 live 端点', () => {
    expect(LIVE_ENDPOINT).toBe('/api/desktop/env/report/live')
  })

  it('fetchLiveReport(workflow)：URL 带 ?workflow=<encodeURIComponent>，credentials same-origin', async () => {
    fetchMock.mockResolvedValue(jsonRes({ overall: 'ok' },
      { headers: { get: k => (k === 'X-V6B-Live-Cache' ? 'miss' : null) } }))
    const r = await fetchLiveReport('missing_node')
    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(fetchMock.mock.calls[0][0]).toBe('/api/desktop/env/report/live?workflow=missing_node')
    expect(fetchMock.mock.calls[0][1]).toEqual({ credentials: 'same-origin' })
    expect(r).toEqual({ report: { overall: 'ok' }, cache: 'miss' })
  })

  it('fetchLiveReport 无参（空串/null）：直接请求端点本身', async () => {
    fetchMock.mockResolvedValue(jsonRes({}))
    await fetchLiveReport('')
    await fetchLiveReport(null)
    expect(fetchMock.mock.calls[0][0]).toBe('/api/desktop/env/report/live')
    expect(fetchMock.mock.calls[1][0]).toBe('/api/desktop/env/report/live')
  })

  it('状态映射：404→notEnabled、401→authNeeded（均不解析业务体）', async () => {
    fetchMock.mockResolvedValue({ status: 404, ok: false, json: async () => ({ message: 'x' }) })
    expect(await fetchLiveReport('all_ok')).toEqual({ notEnabled: true })
    fetchMock.mockResolvedValue({ status: 401, ok: false, json: async () => ({ message: 'x' }) })
    expect(await fetchLiveReport('all_ok')).toEqual({ authNeeded: true })
  })

  it('状态映射：429→busy + 后端 message（响应体无 message 时回退默认文案）', async () => {
    fetchMock.mockResolvedValue({ status: 429, ok: false,
      json: async () => ({ message: '已有真实检测正在进行，请稍后重试' }) })
    expect(await fetchLiveReport('all_ok'))
      .toEqual({ busy: true, message: '已有真实检测正在进行，请稍后重试' })
    fetchMock.mockResolvedValue({ status: 429, ok: false, json: async () => ({}) })
    expect(await realFetchLiveSummary())
      .toEqual({ busy: true, message: '已有真实检测正在进行，请稍后重试' })
  })

  it('状态映射：其他非 2xx 抛 Error（message 取响应体，缺省 HTTP 状态码）', async () => {
    fetchMock.mockResolvedValue({ status: 500, ok: false,
      json: async () => ({ message: '真实检测失败' }) })
    await expect(fetchLiveReport('all_ok')).rejects.toThrow('真实检测失败')
    fetchMock.mockResolvedValue({ status: 503, ok: false, json: async () => ({}) })
    await expect(fetchLiveReport('all_ok')).rejects.toThrow('HTTP 503')
  })

  it('fetchLiveSummary：请求 ?summary=1；worst/runnable/missing 计算正确', async () => {
    fetchMock.mockResolvedValue(jsonRes({ items: RAW_LIVE_ITEMS },
      { headers: { get: k => (k === 'X-V6B-Live-Cache' ? 'miss' : null) } }))
    const s = await realFetchLiveSummary()
    expect(fetchMock.mock.calls[0][0]).toBe('/api/desktop/env/report/live?summary=1')
    expect(fetchMock.mock.calls[0][1]).toEqual({ credentials: 'same-origin' })
    expect(s.state).toBe('ok')
    expect(s.worst).toBe('blocked')           // blocked > missing > unknown > ok
    expect(s.runnable).toBe(1)                // 仅 all_ok 可运行
    expect(s.total).toBe(5)
    expect(s.cache).toBe('miss')
    expect(s.items[1].readiness).toEqual({ cls: 'bad', text: '受阻' })
    expect(s.items[3].missing).toEqual({ nodes: 2, models: 0 })
    expect(s.items[2].missing).toEqual({ nodes: 0, models: 1 })
  })

  it('fetchLiveSummary：label 按 fixture key 查 ENV_FIXTURES（后端 sorted key 下标对位会错位）', async () => {
    fetchMock.mockResolvedValue(jsonRes({ items: RAW_LIVE_ITEMS }))
    const s = await realFetchLiveSummary()
    expect(s.items.map(it => it.fixture))
      .toEqual(['all_ok', 'api_unreachable', 'missing_model', 'missing_node', 'unknown_dynamic'])
    expect(s.items[0].label).toBe('示例基线·全部正常')
    expect(s.items[1].label).toBe('示例基线·ComfyUI 不可达')
    expect(s.items[4].label).toBe('示例基线·动态节点无法判断')
  })

  it('fetchLiveSummary：cache 传导 —— 响应头 hit → 全部 item hit 且顶层 hit；item 内嵌值优先', async () => {
    fetchMock.mockResolvedValue(jsonRes({ items: RAW_LIVE_ITEMS },
      { headers: { get: k => (k === 'X-V6B-Live-Cache' ? 'hit' : null) } }))
    const s = await realFetchLiveSummary()
    expect(s.cache).toBe('hit')
    expect(s.items.every(it => it.cache === 'hit')).toBe(true)
    // item 内嵌 cache 显式 'miss' 时优先于响应头
    const payload = { items: RAW_LIVE_ITEMS.map(it => ({ ...it })) }
    payload.items[0] = { ...payload.items[0], cache: 'miss' }
    fetchMock.mockResolvedValue(jsonRes(payload,
      { headers: { get: k => (k === 'X-V6B-Live-Cache' ? 'hit' : null) } }))
    const s2 = await realFetchLiveSummary()
    expect(s2.items[0].cache).toBe('miss')
    expect(s2.cache).toBe('hit')              // 任一 item hit 即 hit
  })
})

// ===================================================================
describe('EnvCheckCard live 接缝', () => {
  beforeEach(() => {
    fetchLiveSummary.mockReset()
    fetchEnvSummary.mockReset()
    fetchEnvSummary.mockResolvedValue(SYN_SUMMARY)
  })

  const mountCard = async () => {
    const w = mount(EnvCheckCard)
    await flushPromises()
    return w
  }

  it('默认挂载走示例数据：fetchLiveSummary 零调用，切换器默认 synthetic 且含两 option', async () => {
    const w = await mountCard()
    expect(fetchLiveSummary).not.toHaveBeenCalled()
    expect(fetchEnvSummary).toHaveBeenCalledTimes(1)
    const sel = w.find('select.src-toggle')
    expect(sel.exists()).toBe(true)
    expect(sel.element.value).toBe('synthetic')
    expect(sel.findAll('option').map(o => o.text())).toEqual(['示例数据', '真实检测'])
    expect(w.find('.ehead .tag').text()).toBe('示例基线（合成）')
  })

  it('切到 live：fetchLiveSummary 被调，表格 5 行 + 真实检测标签/脚注 + summary emit null', async () => {
    fetchLiveSummary.mockResolvedValue(liveSummaryPayload())
    const w = await mountCard()
    await w.find('select.src-toggle').setValue('live')
    await flushPromises()
    expect(fetchLiveSummary).toHaveBeenCalledTimes(1)
    expect(w.find('.ehead .tag').text()).toBe('真实检测（本机）（≤60s 缓存）')
    expect(w.findAll('tr.scene-row')).toHaveLength(5)
    expect(w.find('.efoot').text())
      .toContain('真实检测：本机只读探测 + ComfyUI API（示例基线 × 本机真实环境')
    // blocked 场景行徽标 =「受阻」（readinessOf 已覆盖）
    const resTexts = w.findAll('tr.scene-row .res').map(t => t.text())
    expect(resTexts).toContain('受阻')
    // live 模式向 App 回传 null（运行前提示仍基于示例数据）
    const emitted = w.emitted('summary')
    expect(emitted).toHaveLength(2)
    expect(emitted[0][0]).toEqual(SYN_SUMMARY)
    expect(emitted[1][0]).toBeNull()
  })

  it('live loading：ehead 状态位显示「真实检测中…」', async () => {
    fetchLiveSummary.mockReturnValue(new Promise(() => {}))
    const w = await mountCard()
    await w.find('select.src-toggle').setValue('live')
    await flushPromises()
    expect(w.find('.ehead').text()).toContain('真实检测中…')
  })

  it('live 未启用：slim 提示需同时设置两个 flag，且可切回示例数据', async () => {
    fetchLiveSummary.mockResolvedValue({ notEnabled: true })
    const w = await mountCard()
    await w.find('select.src-toggle').setValue('live')
    await flushPromises()
    expect(w.find('.envcard.slim').exists()).toBe(true)
    expect(w.text()).toContain('真实检测未启用：需同时设置 V6B_DESKTOP_ENV=1 与 V6B_DESKTOP_LIVE=1')
    // slim 内保留切换器（仅 live 模式），可切回
    await w.find('select.src-toggle').setValue('synthetic')
    await flushPromises()
    expect(w.find('.envcard.slim').exists()).toBe(false)
    expect(w.find('.ehead .tag').text()).toBe('示例基线（合成）')
  })

  it('live 出错：errorMsg 分支 + 重试按钮可再次触发 loadLive', async () => {
    fetchLiveSummary.mockRejectedValue(new Error('真实检测后端 500'))
    const w = await mountCard()
    await w.find('select.src-toggle').setValue('live')
    await flushPromises()
    expect(w.text()).toContain('体检加载失败：真实检测后端 500')
    expect(fetchLiveSummary).toHaveBeenCalledTimes(1)
    await w.find('.ebody button').trigger('click')
    await flushPromises()
    expect(fetchLiveSummary).toHaveBeenCalledTimes(2)
  })

  it('live 忙（429）：ebody 展示后端 message + 重试按钮', async () => {
    fetchLiveSummary.mockResolvedValue({ busy: true, message: '已有真实检测正在进行，请稍后重试' })
    const w = await mountCard()
    await w.find('select.src-toggle').setValue('live')
    await flushPromises()
    expect(w.find('.ebody').text()).toContain('已有真实检测正在进行，请稍后重试')
    expect(w.find('.ebody button').text()).toBe('重试')
  })

  it('live 模式「↻ 重新体检」触发 loadLive（真实重测）', async () => {
    fetchLiveSummary.mockResolvedValue(liveSummaryPayload())
    const w = await mountCard()
    await w.find('select.src-toggle').setValue('live')
    await flushPromises()
    const recheck = w.findAll('.ehead button').find(b => b.text() === '↻ 重新体检')
    await recheck.trigger('click')
    await flushPromises()
    expect(fetchLiveSummary).toHaveBeenCalledTimes(2)
  })
})

// ===================================================================
describe('env-report 页 live 接缝', () => {
  const REPORT = {
    overall: 'missing', generatedAt: '2026-01-01T00:00:00Z', schemaVersion: 1,
    comfy: { base: 'http://127.0.0.1:8188', reachable: true, status: 'ok',
             systemStats: { system: { comfyui_version: '0.3.10' } }, objectInfoNodeCount: 42 },
    base: { os: { system: 'Windows', release: '10', machine: 'AMD64', platform: 'Windows' },
            python: { version: '3.11.8' }, cpu: { logicalCores: 16 },
            memory: { totalGB: 32 }, disk: { currentDriveFreeGB: 120 } },
    gpu: { status: 'ok', devices: ['NVIDIA RTX 4090'] },
    nodes: { installed: ['LoadImage'], missing: [{ classType: 'KSampler', reason: '未安装' }], unknown: [] },
    models: { checkpoints: { 'sdxl.safetensors': { status: 'missing', reason: '文件不存在' } } },
    actions: [{ action: 'install-node', target: 'KSampler', detail: '安装节点包' }],
  }
  const BLOCKED = {
    schemaVersion: 1, overall: 'blocked',
    message: 'ComfyUI API 不可达：连接被拒绝（127.0.0.1:8188）',
    generatedAt: '2026-12-11T00:00:00Z',
    comfy: { base: 'http://127.0.0.1:8188', reachable: false, status: 'blocked', reason: '连接被拒绝' },
    base: { os: { system: 'Windows', release: '10', machine: 'AMD64', platform: 'Windows' },
            python: { version: '3.11.8' }, cpu: { logicalCores: 16 },
            memory: { totalGB: 32 }, disk: { currentDriveFreeGB: 120 } },
    gpu: { status: 'unknown', reason: 'GPU 查询不可用' },
    nodes: { installed: [], missing: [], unknown: [] },
    models: {},
    actions: [{ action: 'check-comfy', target: 'ComfyUI', detail: '确认服务已启动' }],
  }

  // 路由式 stub：/report/live → liveBody；其余（report/latest）→ 合成 REPORT
  const stubFetch = (liveBody, liveCache) => {
    const fetchMock = vi.fn(async url => {
      if (String(url).includes('/api/desktop/env/report/live')) {
        return { status: 200, ok: true, json: async () => liveBody,
                 headers: { get: k => (k === 'X-V6B-Live-Cache' ? liveCache : null) } }
      }
      return { status: 200, ok: true, json: async () => REPORT,
               headers: { get: () => 'fixtures/01_all_ok.json' } }
    })
    vi.stubGlobal('fetch', fetchMock)
    return fetchMock
  }

  const mountPage = async () => {
    const w = mount(EnvReport)
    await flushPromises()
    return w
  }

  afterEach(() => {
    vi.unstubAllGlobals()
    history.replaceState(null, '', '/')   // 清理 ?source= 直达残留，避免跨用例污染
  })

  it('bar 含数据源切换（示例数据/真实检测，默认示例）；synthetic 首载走 report/latest', async () => {
    const fetchMock = stubFetch(BLOCKED, 'miss')
    const w = await mountPage()
    const sel = w.find('select.src-toggle')
    expect(sel.exists()).toBe(true)
    expect(sel.findAll('option').map(o => o.text())).toEqual(['示例数据', '真实检测'])
    expect(sel.element.value).toBe('synthetic')
    expect(w.text()).toContain('示例基线（合成 fixtures）')
    expect(fetchMock.mock.calls[0][0]).toContain('/api/desktop/env/report/latest')
  })

  it('切到 live：请求 ?workflow=missing_node；blocked 横幅渲染 message + 真实检测标签 + ≤60s 缓存标注', async () => {
    const fetchMock = stubFetch(BLOCKED, 'hit')
    const w = await mountPage()
    await w.find('select.src-toggle').setValue('live')
    await flushPromises()
    expect(fetchMock.mock.calls
      .some(c => c[0] === '/api/desktop/env/report/live?workflow=missing_node')).toBe(true)
    const banner = w.find('.live-banner')
    expect(banner.exists()).toBe(true)
    expect(banner.text()).toContain(BLOCKED.message)
    expect(w.text()).toContain('真实检测（本机）· 示例基线 × 真实环境 · 只读')
    expect(w.text()).toContain('（≤60s 缓存）')
    // 明细/建议操作表格对 live 报告直接复用（schema 同构）
    expect(w.text()).toContain('连接被拒绝')
    expect(w.text()).toContain('建议：检查 ComfyUI 服务')
  })

  it('live 404 → 真实检测未启用卡片（两个 flag 文案）', async () => {
    const fetchMock = vi.fn(async url => {
      if (String(url).includes('/api/desktop/env/report/live')) {
        return { status: 404, ok: false, json: async () => ({}) }
      }
      return { status: 200, ok: true, json: async () => REPORT,
               headers: { get: () => 'fixtures/x.json' } }
    })
    vi.stubGlobal('fetch', fetchMock)
    const w = await mountPage()
    await w.find('select.src-toggle').setValue('live')
    await flushPromises()
    expect(w.text()).toContain('真实检测未启用')
    expect(w.text()).toContain('V6B_DESKTOP_LIVE=1')
  })

  it('?source=live 直达真实检测（onMounted 解析 URL）', async () => {
    const fetchMock = stubFetch(BLOCKED, 'miss')
    history.replaceState(null, '', '?source=live')
    const w = await mountPage()
    expect(fetchMock.mock.calls[0][0]).toBe('/api/desktop/env/report/live?workflow=missing_node')
    expect(w.find('.live-banner').exists()).toBe(true)
    expect(w.text()).toContain('真实检测（本机）· 示例基线 × 真实环境 · 只读')
  })
})
