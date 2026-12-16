// 左侧节点库组件（UI v2）：分类/搜索/折叠/卡片点击 emit add。
import { describe, it, expect, vi, beforeAll } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { REGISTRY_FIXTURE } from './fixtures.js'

vi.mock('../src/lib/api', () => ({
  api: { nodeTypes: async () => REGISTRY_FIXTURE },
}))

import { loadRegistry } from '../src/lib/registry'
import NodeLibrary from '../src/components/NodeLibrary.vue'

beforeAll(async () => { await loadRegistry() })

const mountLib = () => mount(NodeLibrary, { props: { ready: true } })

describe('NodeLibrary', () => {
  it('按分类渲染全部五类节点卡片', () => {
    const w = mountLib()
    const cards = w.findAll('.nl-card')
    expect(cards.length).toBe(5)
    expect(w.findAll('.nl-cat').map(c => c.text()))
      .toEqual(['文本', '图像', '视频', '音频', '资产'])
  })

  it('点击卡片 emit add 且带节点类型', async () => {
    const w = mountLib()
    await w.findAll('.nl-card')[0].trigger('click')
    expect(w.emitted('add')[0]).toEqual(['text'])
  })

  it('搜索过滤：命中标题/描述，无结果显示空态', async () => {
    const w = mountLib()
    await w.find('input[type="search"]').setValue('视频')
    expect(w.findAll('.nl-card').map(c => c.find('.nl-name').text()))
      .toEqual(['视频'])
    await w.find('input[type="search"]').setValue('不存在的节点xyz')
    expect(w.findAll('.nl-card').length).toBe(0)
    expect(w.find('.empty').exists()).toBe(true)
  })

  it('未就绪时卡片禁用', () => {
    const w = mount(NodeLibrary, { props: { ready: false } })
    expect(w.findAll('.nl-card').every(c => c.attributes('disabled') !== undefined))
      .toBe(true)
  })

  it('折叠后显示图标 rail，点击仍 emit add，可再展开', async () => {
    const w = mountLib()
    await w.find('.nl-head button').trigger('click')
    expect(w.findAll('.nl-rail').length).toBe(5)
    await w.findAll('.nl-rail')[1].trigger('click')
    expect(w.emitted('add')[0]).toEqual(['image'])
    await w.find('.nl-head button').trigger('click')
    expect(w.findAll('.nl-card').length).toBe(5)
  })
})
