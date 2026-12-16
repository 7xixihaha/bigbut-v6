// 回归钉（UI v2）：run.succeeded / node.cancelled 事件必须被 App 应用——
// 重写时曾遗漏 run.succeeded 分支，导致运行终态后状态条一直停留在「运行中」。
// 用 mock 的 vue-flow/api/sse 挂载整个 App，直接驱动 SSE 回调。
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { REGISTRY_FIXTURE } from './fixtures.js'

const cap = vi.hoisted(() => ({ onEvent: null }))

vi.mock('../src/lib/api', () => {
  const mk = v => vi.fn(async () => v)
  const base = {
    nodeTypes: mk(REGISTRY_FIXTURE),
    createGraph: mk({ graph: { id: 'graph_t1', version: 1 } }),
    saveGraph: mk({ graph: { version: 2 } }),
    runGraph: mk({ run_id: 'run_t1', billing_mode: 'dry-run', estimate: 35 }),
    listGraphs: mk({ graphs: [] }),
    estimatePost: mk({ estimate: 35 }),
    getRun: mk({ charged_total: 7 }),
  }
  return { api: new Proxy(base, {
    get: (t, k) => t[k] ?? (t[k] = vi.fn(async () => ({}))),
  }) }
})

vi.mock('../src/lib/sse', () => ({
  openRunStream: vi.fn((id, h) => { cap.onEvent = h.onEvent; return { close() {} } }),
}))

vi.mock('@vue-flow/core', async () => {
  const { h, ref } = await import('vue')
  const selN = ref([]); const selE = ref([])
  return {
    VueFlow: { name: 'VueFlow', inheritAttrs: false,
               setup(_, { slots }) { return () => h('div', { class: 'vue-flow' }, slots.default?.()) } },
    Handle: { name: 'Handle', inheritAttrs: false, setup() { return () => null } },
    Position: { Left: 'left', Right: 'right', Top: 'top', Bottom: 'bottom' },
    useVueFlow: () => ({ onConnect: vi.fn(), onMoveEnd: vi.fn(), fitView: vi.fn(),
      getSelectedNodes: selN, getSelectedEdges: selE,
      removeNodes: vi.fn(), removeEdges: vi.fn() }),
  }
})
vi.mock('@vue-flow/background', async () => {
  const { h } = await import('vue')
  return { Background: { setup() { return () => h('div') } } }
})
vi.mock('@vue-flow/controls', async () => {
  const { h } = await import('vue')
  return { Controls: { setup() { return () => h('div') } } }
})
vi.mock('@vue-flow/minimap', async () => {
  const { h } = await import('vue')
  return { MiniMap: { setup() { return () => h('div') } } }
})
vi.mock('../src/components/EnvCheckCard.vue', async () => {
  const { h } = await import('vue')
  return { default: { setup() { return () => h('div', { class: 'env-card-stub' }) } } }
})

import App from '../src/App.vue'

const mountApp = async () => {
  const w = mount(App)
  await flushPromises()          // loadRegistry + restoreLastGraph
  return w
}

describe('App 运行事件应用（UI v2 回归）', () => {
  beforeEach(() => { localStorage.clear(); cap.onEvent = null })

  it('run.succeeded 终态：状态条变为已完成并展示计费，run.status 翻转', async () => {
    const w = await mountApp()
    await w.findAll('.nl-card')[0].trigger('click')   // 添加 text 节点
    await flushPromises()
    const runBtn = w.findAll('button').find(b => b.text().includes('运行'))
    await runBtn.trigger('click')
    await flushPromises()                             // persist → runGraph → openRunStream
    expect(cap.onEvent).toBeTruthy()
    const nid = window.__v6b.vfNodes.value[0].id

    cap.onEvent('run.started', { run_id: 'run_t1' })
    cap.onEvent('node.progress', { node_id: nid, progress: 50 })
    expect(window.__v6b.run.status).toBe('running')
    expect(window.__v6b.vfNodes.value[0].data.rt.progress).toBe(50)

    cap.onEvent('run.succeeded', { run_id: 'run_t1', charged_total: 7 })
    await flushPromises()
    expect(window.__v6b.run.status).toBe('succeeded')     // ← 回归点：遗漏分支时停留 running
    expect(window.__v6b.run.chargedTotal).toBe(7)
    const sb = w.find('.statusbar')
    expect(sb.exists()).toBe(true)
    expect(sb.text()).toContain('已完成')
    expect(sb.text()).toContain('7 分')
    w.unmount()
  })

  it('node.cancelled：对应节点状态置 cancelled（v1 行为保留）', async () => {
    const w = await mountApp()
    await w.findAll('.nl-card')[0].trigger('click')
    await flushPromises()
    const runBtn = w.findAll('button').find(b => b.text().includes('运行'))
    await runBtn.trigger('click')
    await flushPromises()
    const nid = window.__v6b.vfNodes.value[0].id
    cap.onEvent('node.started', { node_id: nid })
    cap.onEvent('node.cancelled', { node_id: nid })
    expect(window.__v6b.vfNodes.value[0].data.rt.status).toBe('cancelled')
    w.unmount()
  })
})
