// 连线合法性（lib/registry canConnect）：UI v2 画布连线的核心纯逻辑。
// 注册表经 mock api 离线装载；端口 id/kind 与服务端 registry.py 对齐。
import { describe, it, expect, vi, beforeAll } from 'vitest'
import { REGISTRY_FIXTURE } from './fixtures.js'

vi.mock('../src/lib/api', () => ({
  api: { nodeTypes: async () => REGISTRY_FIXTURE },
}))

import { loadRegistry, canConnect, def, allTypes } from '../src/lib/registry'

beforeAll(async () => { await loadRegistry() })

const node = (id, type) => ({ id, type, data: { g: { type } } })
const byId = list => Object.fromEntries(list.map(n => [n.id, n]))

describe('registry canConnect', () => {
  const nodes = byId([node('a', 'text'), node('b', 'image'), node('c', 'audio'),
                       node('d', 'video'), node('e', 'asset')])

  it('kind 相同可连（text.out → image.prompt）', () => {
    expect(canConnect(nodes, { source: 'a', target: 'b',
      sourceHandle: 'out', targetHandle: 'prompt' })).toBe(true)
  })

  it('kind 不同且非 any 拒连（image.out → audio.text）', () => {
    expect(canConnect(nodes, { source: 'b', target: 'c',
      sourceHandle: 'out', targetHandle: 'text' })).toBe(false)
  })

  it('any 输出兼容任意输入（asset.out → video.ref_audio）', () => {
    expect(canConnect(nodes, { source: 'e', target: 'd',
      sourceHandle: 'out', targetHandle: 'ref_audio' })).toBe(true)
  })

  it('自身连自身拒绝', () => {
    expect(canConnect(nodes, { source: 'a', target: 'a',
      sourceHandle: 'out', targetHandle: 'text' })).toBe(false)
  })

  it('未知端口拒绝', () => {
    expect(canConnect(nodes, { source: 'a', target: 'b',
      sourceHandle: 'nope', targetHandle: 'prompt' })).toBe(false)
    expect(canConnect(nodes, { source: 'a', target: 'b',
      sourceHandle: 'out', targetHandle: 'nope' })).toBe(false)
  })

  it('注册表五类齐全，端口 id 与服务端契约一致', () => {
    expect(allTypes().sort()).toEqual(['asset', 'audio', 'image', 'text', 'video'])
    expect(def('image').inputs.map(p => p.id)).toEqual(['prompt', 'refs'])
    expect(def('video').outputs[0].id).toBe('out')
  })
})
