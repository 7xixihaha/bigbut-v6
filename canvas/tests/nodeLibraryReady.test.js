// 回归钉：注册表为异步装载（loadRegistry 在 App onMounted 内 await），
// 节点库若在装载前挂载，items 计算必须依赖 ready 翻转重算，否则首屏空列表（UI v2 回归）。
import { describe, it, expect, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { REGISTRY_FIXTURE } from './fixtures.js'

vi.mock('../src/lib/api', () => ({
  api: { nodeTypes: async () => REGISTRY_FIXTURE },
}))

import { loadRegistry } from '../src/lib/registry'
import NodeLibrary from '../src/components/NodeLibrary.vue'

describe('NodeLibrary 异步注册表就绪', () => {
  it('装载前挂载为空，loadRegistry + ready 翻转后卡片出现', async () => {
    const w = mount(NodeLibrary, { props: { ready: false } })
    expect(w.findAll('.nl-card').length).toBe(0)   // 注册表未装载
    await loadRegistry()
    await w.setProps({ ready: true })
    expect(w.findAll('.nl-card').length).toBe(5)
  })
})
