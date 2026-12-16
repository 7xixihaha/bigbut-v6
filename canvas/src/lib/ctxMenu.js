// 画布右键菜单状态（UI v2 交互补齐）：状态工厂 + 位置夹紧纯函数，便于单测。
// Vue Flow 事件接线在 App.vue（本模块不 import vue-flow，保持可独立测试）。
import { reactive } from 'vue'

// 菜单位置夹紧：完整落在视口内（四周留 4px；尺寸未知按 0 处理）。
export function clampMenuPos(x, y, w, h, vw, vh) {
  const cx = Math.max(4, Math.min(x, Math.max(4, vw - w - 4)))
  const cy = Math.max(4, Math.min(y, Math.max(4, vh - h - 4)))
  return { x: cx, y: cy }
}

export function createCtxMenu() {
  const state = reactive({ open: false, kind: 'canvas', x: 0, y: 0,
                           flow: null, node: null, edge: null })
  return {
    state,
    // 空白画布右键：记录屏幕坐标（菜单定位）+ flow 坐标（就地添加节点）。
    openCanvas(ev, flowPt) {
      state.open = true
      state.kind = 'canvas'
      state.node = null
      state.edge = null
      state.x = ev?.clientX ?? 0
      state.y = ev?.clientY ?? 0
      state.flow = flowPt || null
    },
    openNode(ev, node) {
      state.open = true
      state.kind = 'node'
      state.edge = null
      state.node = node || null
      state.x = ev?.clientX ?? 0
      state.y = ev?.clientY ?? 0
      state.flow = null
    },
    openEdge(ev, edge) {
      state.open = true
      state.kind = 'edge'
      state.node = null
      state.edge = edge || null
      state.x = ev?.clientX ?? 0
      state.y = ev?.clientY ?? 0
      state.flow = null
    },
    close() {
      state.open = false
      state.node = null
      state.edge = null
      state.flow = null
    },
  }
}
