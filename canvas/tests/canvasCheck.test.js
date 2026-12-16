// A16 C/B 前端接缝测试：
// 1) canvasVerdict：overall → 徽标（缺节点 > 缺模型 > 可运行 / unknown → 结构可运行（模型未检测））；
// 2) fetchCanvasCheck：URL 拼接、401/404(not_found)/其他非 2xx 映射；
// 3) envCaps：DESKTOP_BUILD 仅 VITE_V6B_DESKTOP=1 为真；fetchEnvCaps 失败一律 {env:false,live:false}；
// 4) EnvCheckCard 当前画布分区：无 graphId 禁用+提示；检测成功渲染 verdict/message/缺失项；
//    notFound 提示；graphId 变化作废旧结果；
// 5) Web 构建（不 mock envCaps → DESKTOP_BUILD=false）：数据源切换器不渲染（live 隐藏）。
// 全部 mock / stub，不发任何真实网络请求。
import { describe, it, expect, vi, afterEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import EnvCheckCard from '../src/components/EnvCheckCard.vue'
import { canvasVerdict, fetchCanvasCheck } from '../src/lib/canvasCheck'

// 只 mock 拉取层；canvasVerdict 用真实实现（判定映射是钉住的行为）。
vi.mock('../src/lib/canvasCheck', async (importOriginal) => {
  const mod = await importOriginal()
  return { ...mod, fetchCanvasCheck: vi.fn() }
})

// 摘要 mock：主区块渲染需要成功的 fetchEnvSummary（否则 cc 分区不在 DOM）。
const SUMMARY = {
  state: 'ok', worst: 'ok', runnable: 5, total: 5,
  synthetic: 'desktop_env/fixtures/01_all_ok.json',
  items: [{ fixture: 'all_ok', label: '示例基线·全部正常',
            report: { comfy: { reachable: true }, nodes: { missing: [] }, models: {} },
            readiness: { cls: 'ok', text: '可运行' }, missing: { nodes: 0, models: 0 } }],
}
vi.mock('../src/lib/envReport', async (importOriginal) => {
  const mod = await importOriginal()
  return { ...mod, fetchEnvSummary: vi.fn(async () => SUMMARY) }
})

afterEach(() => {
  fetchCanvasCheck.mockReset()
  vi.unstubAllGlobals()
})

// ===================================================================
describe('canvasVerdict 判定映射', () => {
  it('空/异常响应 → 无法判断（warn）', () => {
    expect(canvasVerdict(null)).toEqual({ cls: 'warn', text: '无法判断' })
    expect(canvasVerdict({})).toEqual({ cls: 'warn', text: '无法判断' })
  })

  it('overall=missing：structure 缺失优先 → 缺节点', () => {
    expect(canvasVerdict({
      overall: 'missing',
      structure: { verdict: 'missing', missingPorts: 1 },
      models: { status: 'unknown', missing: [] },
    })).toEqual({ cls: 'bad', text: '缺节点' })
    // models 缺失（nodesLive 缺失兜底也归缺节点）
    expect(canvasVerdict({
      overall: 'missing', structure: { verdict: 'ok', missingPorts: 0 },
      models: { status: 'missing', missing: [{ category: 'checkpoints', name: 'a.safetensors' }] },
    })).toEqual({ cls: 'bad', text: '缺模型' })
    expect(canvasVerdict({
      overall: 'missing', structure: { verdict: 'ok', missingPorts: 0 },
      models: { status: 'ok', missing: [] },
    })).toEqual({ cls: 'bad', text: '缺节点' })
  })

  it('overall=ok → 可运行；unknown → 结构可运行（模型未检测）', () => {
    expect(canvasVerdict({ overall: 'ok' })).toEqual({ cls: 'ok', text: '可运行' })
    expect(canvasVerdict({
      overall: 'unknown', structure: { verdict: 'ok', missingPorts: 0 },
      models: { status: 'unknown', missing: [] },
    })).toEqual({ cls: 'warn', text: '结构可运行（模型未检测）' })
  })
})

// ===================================================================
describe('fetchCanvasCheck 状态映射', () => {
  // 组件接缝 mock 把 fetchCanvasCheck 换成了空 vi.fn；状态映射钉真实实现。
  let realFetchCanvasCheck
  beforeAll(async () => {
    realFetchCanvasCheck = (await vi.importActual('../src/lib/canvasCheck')).fetchCanvasCheck
  })

  it('URL：/api/canvas/graphs/<id>/env-check + same-origin', async () => {
    const fm = vi.fn(async () => ({ status: 200, ok: true, json: async () => ({}) }))
    vi.stubGlobal('fetch', fm)
    await realFetchCanvasCheck('graph_abc')
    expect(fm.mock.calls[0][0]).toBe('/api/canvas/graphs/graph_abc/env-check')
    expect(fm.mock.calls[0][1]).toEqual({ credentials: 'same-origin' })
  })

  it('401 → authNeeded；404+not_found → notFound；其他非 2xx 抛错（message 取响应体）', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => ({ status: 401, ok: false, json: async () => ({}) })))
    expect(await realFetchCanvasCheck('g')).toEqual({ authNeeded: true })
    vi.stubGlobal('fetch', vi.fn(async () => ({
      status: 404, ok: false, json: async () => ({ error_code: 'not_found' }) })))
    expect(await realFetchCanvasCheck('g')).toEqual({ notFound: true })
    vi.stubGlobal('fetch', vi.fn(async () => ({
      status: 500, ok: false, json: async () => ({ message: '服务器内部错误' }) })))
    await expect(realFetchCanvasCheck('g')).rejects.toThrow('服务器内部错误')
  })
})

// ===================================================================
describe('envCaps（真实模块，动态 import 控制构建标志）', () => {
  afterEach(() => {
    vi.unstubAllEnvs()
    vi.resetModules()
  })

  it('DESKTOP_BUILD 仅在 VITE_V6B_DESKTOP=1 时为真', async () => {
    vi.resetModules()   // 顶部组件导入已缓存 envCaps；重置后 stubEnv 才生效
    vi.stubEnv('VITE_V6B_DESKTOP', '1')
    let m = await import('../src/lib/envCaps')
    expect(m.DESKTOP_BUILD).toBe(true)
    vi.resetModules()
    vi.stubEnv('VITE_V6B_DESKTOP', '')
    m = await import('../src/lib/envCaps')
    expect(m.DESKTOP_BUILD).toBe(false)
    vi.resetModules()
    m = await import('../src/lib/envCaps')
    expect(m.DESKTOP_BUILD).toBe(false)   // 未设置同样为假（Web 构建）
  })

  it('fetchEnvCaps：200 按 body 取布尔；404/网络失败 → {env:false,live:false}', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => ({
      status: 200, ok: true, json: async () => ({ ok: true, env: true, live: true }) })))
    let m = await import('../src/lib/envCaps')
    expect(await m.fetchEnvCaps()).toEqual({ env: true, live: true })
    vi.stubGlobal('fetch', vi.fn(async () => ({ status: 404, ok: false })))
    vi.resetModules()
    m = await import('../src/lib/envCaps')
    expect(await m.fetchEnvCaps()).toEqual({ env: false, live: false })
    vi.stubGlobal('fetch', vi.fn(async () => { throw new TypeError('network down') }))
    expect(await m.fetchEnvCaps()).toEqual({ env: false, live: false })
  })
})

// ===================================================================
describe('EnvCheckCard 当前画布分区（cc）', () => {
  const REPORT_UNKNOWN = {
    schemaVersion: 1, overall: 'unknown',
    graphId: 'graph_1', graphTitle: '测试画布',
    nodes: { total: 3, byType: { text: 2, video: 1 } },
    structure: { verdict: 'ok', missingPorts: 0, unknownTypes: [] },
    checks: [], nodesLive: { status: 'unknown', missing: [] },
    models: { status: 'unknown', missing: [], reason: '本环境未开启本机真实检测' },
    missing: { nodes: 0, models: 0 },
    message: '画布连线检查通过：共 3 节点（text×2、video×1）；本环境未开启本机真实检测。',
  }

  const mountCard = async (graphId = '') => {
    const w = mount(EnvCheckCard, { props: { graphId } })
    await flushPromises()
    return w
  }

  it('无 graphId：按钮禁用 + 「画布尚未保存」提示', async () => {
    const w = await mountCard('')
    const btn = w.findAll('button').find(b => b.text() === '检测当前画布')
    expect(btn.exists()).toBe(true)
    expect(btn.attributes('disabled')).toBeDefined()
    expect(w.find('.cc').text()).toContain('画布尚未保存')
    expect(fetchCanvasCheck).not.toHaveBeenCalled()
  })

  it('检测成功：渲染 verdict（unknown → 结构可运行（模型未检测））+ message', async () => {
    fetchCanvasCheck.mockResolvedValue({ report: REPORT_UNKNOWN })
    const w = await mountCard('graph_1')
    const btn = w.findAll('button').find(b => b.text() === '检测当前画布')
    await btn.trigger('click')
    await flushPromises()
    expect(fetchCanvasCheck).toHaveBeenCalledWith('graph_1')
    expect(w.find('.cc .res').text()).toBe('结构可运行（模型未检测）')
    expect(w.find('.cc').text()).toContain('3 节点')
    expect(w.find('.cc').text()).toContain('本环境未开启本机真实检测')
  })

  it('missing 报告：缺节点 verdict + 缺失节点/模型明细行', async () => {
    fetchCanvasCheck.mockResolvedValue({ report: {
      ...REPORT_UNKNOWN, overall: 'missing',
      structure: { verdict: 'missing', missingPorts: 1, unknownTypes: [] },
      nodesLive: { status: 'missing', missing: ['TotallyMissingNode'] },
      models: { status: 'missing',
                missing: [{ category: 'checkpoints', name: 'x.safetensors' }] },
      missing: { nodes: 1, models: 1 },
      message: '画布缺节点：1 处视频模式必需端口未连线；缺模型 1 项。',
    } })
    const w = await mountCard('graph_1')
    await w.findAll('button').find(b => b.text() === '检测当前画布').trigger('click')
    await flushPromises()
    expect(w.find('.cc .res').text()).toBe('缺节点')
    expect(w.find('.cc').text()).toContain('TotallyMissingNode')
    expect(w.find('.cc').text()).toContain('checkpoints / x.safetensors')
  })

  it('notFound：ccMsg 显示「画布不存在或已删除」，不渲染 verdict', async () => {
    fetchCanvasCheck.mockResolvedValue({ notFound: true })
    const w = await mountCard('graph_gone')
    await w.findAll('button').find(b => b.text() === '检测当前画布').trigger('click')
    await flushPromises()
    expect(w.find('.cc .res').exists()).toBe(false)
    expect(w.find('.cc').text()).toContain('画布不存在或已删除')
  })

  it('graphId 变化：旧结果作废（verdict 与 message 清空）', async () => {
    fetchCanvasCheck.mockResolvedValue({ report: REPORT_UNKNOWN })
    const w = await mountCard('graph_1')
    await w.findAll('button').find(b => b.text() === '检测当前画布').trigger('click')
    await flushPromises()
    expect(w.find('.cc .res').exists()).toBe(true)
    await w.setProps({ graphId: 'graph_2' })
    await flushPromises()
    expect(w.find('.cc .res').exists()).toBe(false)
    expect(w.find('.cc').text()).not.toContain('本环境未开启本机真实检测')
  })
})

// ===================================================================
describe('Web 构建隐藏 live 切换（不 mock envCaps → DESKTOP_BUILD=false）', () => {
  it('默认挂载不渲染 .src-toggle（live 入口不可见，也不发 capabilities 请求）', async () => {
    const fm = vi.fn(async () => ({ status: 200, ok: true, json: async () => ({}) }))
    vi.stubGlobal('fetch', fm)
    const w = mount(EnvCheckCard)
    await flushPromises()
    expect(w.find('select.src-toggle').exists()).toBe(false)
    // fetchEnvSummary 走 mock，真实 fetch 仅可能被 capabilities 触发——Web 构建不应发生
    const capsCalls = fm.mock.calls.filter(c => String(c[0]).includes('/capabilities'))
    expect(capsCalls).toHaveLength(0)
  })
})
