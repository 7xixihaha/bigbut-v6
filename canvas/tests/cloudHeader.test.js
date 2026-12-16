import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import EnvCheckCard from '../src/components/EnvCheckCard.vue'

const SUMMARY = {
  state: 'ok', worst: 'missing', runnable: 1, total: 5,
  synthetic: 'desktop_env/fixtures/01_all_ok.json',
  items: [{ fixture: 'all_ok', label: '示例基线·全部正常',
    report: { comfy: { reachable: false, reason: '连接被拒绝' }, gpu: { devices: [] },
              nodes: { missing: [] }, models: {} },
    readiness: { cls: 'bad', text: '受阻' }, missing: { nodes: 0, models: 0 } }],
}

vi.mock('../src/lib/envReport', async (importOriginal) => {
  const mod = await importOriginal()
  return { ...mod, fetchEnvSummary: vi.fn(async () => SUMMARY) }
})
vi.mock('../src/lib/envCaps', async (importOriginal) => {
  const mod = await importOriginal()
  return { ...mod, DESKTOP_BUILD: true, fetchEnvCaps: vi.fn(async () => ({ env: true, live: true })) }
})
vi.mock('../src/lib/cloudCheck', () => ({
  fetchCloudCheck: vi.fn(async () => ({
    state: 'ok', overall: 'ok',
    targets: [
      { key: 'v6', label: 'V6 主站', reachable: true, status: 200, latency_ms: 1200 },
      { key: 'relay', label: 'API 中转站', reachable: true, status: 200, latency_ms: 800 },
    ],
  })),
}))

beforeEach(() => {
  localStorage.clear()
  vi.spyOn(window, 'open').mockImplementation(() => null)
})

describe('云模式顶部状态', () => {
  it('切到云模式后顶部显示云端可用，本机基线降为参考', async () => {
    const w = mount(EnvCheckCard)
    await flushPromises()
    const cloudBtn = w.findAll('.modebar button').find(b => b.text() === '云模式')
    expect(cloudBtn).toBeTruthy()
    await cloudBtn.trigger('click')
    await flushPromises()
    const head = w.find('.ehead')
    expect(head.text()).toContain('总状态：云端可用')
    expect(head.text()).toContain('本机示例基线 1/5')
  })
})
