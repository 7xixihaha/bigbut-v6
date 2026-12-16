// 画布右键菜单（UI v2 交互补齐）：CanvasContextMenu 组件 + ctxMenu 状态库。
// 覆盖：三种 kind 的项集与动作 emit / 标题头渲染 / clampMenuPos 视口夹紧 /
// createCtxMenu 打开-关闭-换源（画布↔节点↔边）状态机（坐标与 flow 点随源更新）。
import { describe, it, expect } from 'vitest'
import { mount } from '@vue/test-utils'
import CanvasContextMenu from '../src/components/CanvasContextMenu.vue'
import { clampMenuPos, createCtxMenu } from '../src/lib/ctxMenu'

const findBtn = (w, text) =>
  w.findAll('button').find(b => b.text().includes(text))

describe('CanvasContextMenu · canvas kind', () => {
  it('五类节点 + 适应画布 + 重置缩放，add 携带节点类型', async () => {
    const w = mount(CanvasContextMenu, { props: { x: 40, y: 60, kind: 'canvas' } })
    for (const t of ['文本节点', '图像节点', '视频节点', '音频节点', '资产节点',
                     '适应画布', '重置缩放']) {
      expect(findBtn(w, t), t).toBeTruthy()
    }
    await findBtn(w, '文本节点').trigger('click')
    expect(w.emitted('add')).toEqual([['text']])
    await findBtn(w, '音频节点').trigger('click')
    expect(w.emitted('add')[1]).toEqual(['audio'])
    await findBtn(w, '适应画布').trigger('click')
    expect(w.emitted('fit')).toBeTruthy()
    await findBtn(w, '重置缩放').trigger('click')
    expect(w.emitted('zoomReset')).toBeTruthy()
    expect(w.emitted('delete')).toBeUndefined()
  })

  it('渲染后夹紧到视口内（防溢出）', async () => {
    const w = mount(CanvasContextMenu, { props: { x: 5000, y: 5000, kind: 'canvas' } })
    await w.vm.$nextTick()
    await w.vm.$nextTick()   // onMounted 内 nextTick 后才写 pos
    // jsdom 无布局：offsetWidth/Height 为 0 → 走 180/220 估宽高兜底再夹紧
    const style = w.find('.ctx-menu').attributes('style') || ''
    expect(style).toContain(`left: ${window.innerWidth - 180 - 4}px`)
    expect(style).toContain(`top: ${window.innerHeight - 220 - 4}px`)
  })
})

describe('CanvasContextMenu · node / edge kind', () => {
  it('节点菜单：标题头 + 运行/复制/删除，emit 对应动作', async () => {
    const w = mount(CanvasContextMenu, {
      props: { x: 10, y: 10, kind: 'node', nodeTitle: '④资产·主角' },
    })
    expect(w.find('.ctx-head').text()).toBe('④资产·主角')
    expect(findBtn(w, '从此节点运行')).toBeTruthy()
    expect(findBtn(w, '复制节点')).toBeTruthy()
    expect(findBtn(w, '删除节点')).toBeTruthy()
    await findBtn(w, '从此节点运行').trigger('click')
    expect(w.emitted('run')).toBeTruthy()
    await findBtn(w, '复制节点').trigger('click')
    expect(w.emitted('copy')).toBeTruthy()
    await findBtn(w, '删除节点').trigger('click')
    expect(w.emitted('delete')).toBeTruthy()
  })

  it('节点菜单无标题时不渲染标题头', () => {
    const w = mount(CanvasContextMenu, { props: { kind: 'node' } })
    expect(w.find('.ctx-head').exists()).toBe(false)
  })

  it('边菜单：仅删除连线', async () => {
    const w = mount(CanvasContextMenu, { props: { kind: 'edge' } })
    expect(w.findAll('button').length).toBe(1)
    await findBtn(w, '删除连线').trigger('click')
    expect(w.emitted('delete')).toBeTruthy()
    expect(w.emitted('run')).toBeUndefined()
  })
})

describe('clampMenuPos', () => {
  it('视口内原样返回', () => {
    expect(clampMenuPos(100, 80, 180, 220, 1024, 768))
      .toEqual({ x: 100, y: 80 })
  })
  it('越界右/下夹到边界（留 4px）', () => {
    expect(clampMenuPos(5000, 5000, 180, 220, 1024, 768))
      .toEqual({ x: 1024 - 180 - 4, y: 768 - 220 - 4 })
  })
  it('负坐标夹到 4；菜单大于视口夹到 4', () => {
    expect(clampMenuPos(-50, -50, 180, 220, 1024, 768)).toEqual({ x: 4, y: 4 })
    expect(clampMenuPos(10, 10, 2000, 2000, 1024, 768)).toEqual({ x: 4, y: 4 })
  })
})

describe('createCtxMenu 状态机', () => {
  it('openCanvas 记录屏幕坐标与 flow 坐标（就地添加节点用）', () => {
    const m = createCtxMenu()
    m.openCanvas({ clientX: 300, clientY: 200, preventDefault() {} },
                 { x: 42, y: -7 })
    expect(m.state.open).toBe(true)
    expect(m.state.kind).toBe('canvas')
    expect(m.state.x).toBe(300)
    expect(m.state.y).toBe(200)
    expect(m.state.flow).toEqual({ x: 42, y: -7 })
    expect(m.state.node).toBeNull()
  })

  it('openNode / openEdge 切换来源并清空他源', () => {
    const m = createCtxMenu()
    const node = { id: 'n1' }
    m.openNode({ clientX: 11, clientY: 22 }, node)
    expect(m.state.kind).toBe('node')
    expect(m.state.node).toStrictEqual(node)
    expect(m.state.flow).toBeNull()
    m.openEdge({ clientX: 5, clientY: 6 }, { id: 'e1' })
    expect(m.state.kind).toBe('edge')
    expect(m.state.edge).toEqual({ id: 'e1' })
    expect(m.state.node).toBeNull()
    expect(m.state.open).toBe(true)
  })

  it('close 关闭并清空全部来源；缺省事件坐标为 0', () => {
    const m = createCtxMenu()
    m.openNode(null, { id: 'n1' })
    expect(m.state.x).toBe(0)
    m.close()
    expect(m.state.open).toBe(false)
    expect(m.state.node).toBeNull()
    expect(m.state.edge).toBeNull()
    expect(m.state.flow).toBeNull()
  })
})
