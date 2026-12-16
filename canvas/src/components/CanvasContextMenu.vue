<script setup>
// 画布右键菜单（UI v2 交互补齐）：空白画布=五类节点（就地添加）+适应画布+重置缩放；
// 节点=从此节点运行/复制/删除；边=删除。项集随 kind 切换；动作 emit 给 App 执行。
// 位置由父组件传屏幕坐标，本组件渲染后测量尺寸夹紧到视口内防溢出；
// 根节点 @mousedown.stop 防止 App 的全局 mousedown 关闭器抢在 click 前关掉菜单。
import { ref, onMounted, nextTick } from 'vue'
import { clampMenuPos } from '../lib/ctxMenu'

const props = defineProps({
  x: { type: Number, default: 0 },
  y: { type: Number, default: 0 },
  kind: { type: String, default: 'canvas' },  // canvas | node | edge
  nodeTitle: { type: String, default: '' },
})
const emit = defineEmits(['add', 'fit', 'zoomReset', 'delete', 'copy', 'run'])

// 与节点库同一套五类映射（图标/文案对齐 TYPE_META；类型仍以注册表为唯一事实源）
const NODE_ITEMS = [
  { type: 'text', label: '📝 文本节点' },
  { type: 'image', label: '🖼️ 图像节点' },
  { type: 'video', label: '🎬 视频节点' },
  { type: 'audio', label: '🔊 音频节点' },
  { type: 'asset', label: '📎 资产节点' },
]

const el = ref(null)
const pos = ref({ x: props.x, y: props.y })

onMounted(() => {
  nextTick(() => {
    const w = el.value?.offsetWidth || 180
    const h = el.value?.offsetHeight || 220
    pos.value = clampMenuPos(props.x, props.y, w, h,
                             window.innerWidth, window.innerHeight)
  })
})
</script>

<template>
  <div ref="el" class="ctx-menu" :style="{ left: pos.x + 'px', top: pos.y + 'px' }"
       role="menu" @mousedown.stop @contextmenu.prevent>
    <template v-if="kind === 'canvas'">
      <button v-for="it in NODE_ITEMS" :key="it.type" class="ctx-item" role="menuitem"
              @click="emit('add', it.type)">{{ it.label }}</button>
      <div class="ctx-sep"></div>
      <button class="ctx-item" role="menuitem" @click="emit('fit')">适应画布</button>
      <button class="ctx-item" role="menuitem" @click="emit('zoomReset')">重置缩放</button>
    </template>
    <template v-else-if="kind === 'node'">
      <div v-if="nodeTitle" class="ctx-head" :title="nodeTitle">{{ nodeTitle }}</div>
      <button class="ctx-item" role="menuitem" @click="emit('run')">▶ 从此节点运行</button>
      <button class="ctx-item" role="menuitem" @click="emit('copy')">复制节点</button>
      <div class="ctx-sep"></div>
      <button class="ctx-item danger" role="menuitem" @click="emit('delete')">删除节点</button>
    </template>
    <template v-else-if="kind === 'edge'">
      <button class="ctx-item danger" role="menuitem" @click="emit('delete')">删除连线</button>
    </template>
  </div>
</template>

<style scoped>
.ctx-menu {
  position: fixed; z-index: 55; min-width: 148px;
  background: var(--panel-2); border: 1px solid var(--line); border-radius: 8px;
  box-shadow: 0 6px 24px rgba(0, 0, 0, 0.4);
  padding: 4px; display: flex; flex-direction: column;
}
.ctx-head {
  font-size: 11px; color: var(--ink-dim); padding: 4px 8px 5px;
  max-width: 200px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
.ctx-item {
  text-align: left; border: 0; background: transparent; color: var(--ink);
  font-size: 12px; padding: 6px 9px; border-radius: 6px; white-space: nowrap;
}
.ctx-item:hover { background: rgba(79, 140, 255, 0.12); }
.ctx-item.danger { color: var(--bad); }
.ctx-item.danger:hover { background: rgba(226, 72, 72, 0.12); }
.ctx-sep { height: 1px; background: var(--line); margin: 3px 4px; }
</style>
