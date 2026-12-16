<script setup>
// 通用节点卡片（UI v2）：五类节点共用；左缘按节点类别着色，端口由注册表定义渲染（左入右出）。
// 运行状态/进度来自 node.data.rt（由 App 的事件流写入，不随图保存）。
import { computed } from 'vue'
import { Handle, Position } from '@vue-flow/core'
import { KIND_COLOR, KIND_LABEL } from '../lib/registry'

const props = defineProps({
  node: { type: Object, required: true }, // vue-flow 节点对象
})

const g = computed(() => props.node.data?.g || {})
const rt = computed(() => props.node.data?.rt || {})
const d = computed(() => props.node.data?.def || { inputs: [], outputs: [] })
const params = computed(() => g.value.params || {})
const kindColor = computed(() => KIND_COLOR[g.value.type] || '#55606c')

const previewText = computed(() => {
  const p = params.value
  return p.prompt || p.text || p.asset_id || ''
})

const statusText = {
  idle: '', queued: '排队', running: '运行', succeeded: '完成',
  failed: '失败', cancelled: '已取消',
}
</script>

<template>
  <div class="ncard" :class="{ selected: node.selected }"
       :style="{ '--kind': kindColor }">
    <!-- 同侧多端口按序号纵向分布，避免把手重叠（image/video 有 2 个输入） -->
    <Handle v-for="(p, i) in d.inputs" :key="'in-' + p.id" type="target" :id="p.id"
            :position="Position.Left"
            :style="{ background: KIND_COLOR[p.kind], top: ((i + 1) * 100 / (d.inputs.length + 1)) + '%' }" />
    <Handle v-for="(p, i) in d.outputs" :key="'out-' + p.id" type="source" :id="p.id"
            :position="Position.Right"
            :style="{ background: KIND_COLOR[p.kind], top: ((i + 1) * 100 / (d.outputs.length + 1)) + '%' }" />

    <div class="nhead">
      <span class="nico" aria-hidden="true">{{ g.type === 'text' ? '📝' : g.type === 'image' ? '🖼️'
        : g.type === 'video' ? '🎬' : g.type === 'audio' ? '🔊' : '📎' }}</span>
      <span class="ntitle" :title="g.title">{{ g.title || d.title || node.type }}</span>
      <span class="dot" :class="'st-' + (rt.status || 'idle')" :title="rt.error || ''"></span>
    </div>
    <div class="nbody">
      <div class="pv" :title="previewText">{{ previewText || '（未填参数）' }}</div>
    </div>
    <div v-if="rt.text" class="nres" :title="rt.text">{{ rt.text }}</div>
    <div v-if="rt.error" class="nerr">{{ rt.error }}</div>
    <div class="nfoot">
      <span class="pts">{{ statusText[rt.status] || '' }}{{ rt.progress ? ' ' + rt.progress + '%' : '' }}</span>
      <span class="bar" v-if="rt.status === 'running'"><i :style="{ width: (rt.progress || 0) + '%' }"></i></span>
      <span class="pts">{{ d.points_default != null ? d.points_default + ' 分' : '' }}</span>
    </div>
    <div class="nports">
      <span v-for="p in d.inputs" :key="'l-' + p.id" class="pl"
            :style="{ color: KIND_COLOR[p.kind] }">{{ p.label || KIND_LABEL[p.kind] }}</span>
      <span class="sp"></span>
      <span v-for="p in d.outputs" :key="'r-' + p.id" class="pl"
            :style="{ color: KIND_COLOR[p.kind] }">{{ p.label || KIND_LABEL[p.kind] }}</span>
    </div>
  </div>
</template>

<style scoped>
.ncard {
  width: 200px; background: var(--panel-2);
  border: 1px solid var(--line); border-left: 3px solid var(--kind, #55606c);
  border-radius: 10px; font-size: 12px; user-select: none;
  box-shadow: 0 2px 10px rgba(0, 0, 0, 0.25);
}
.ncard.selected {
  border-color: var(--accent); box-shadow: 0 0 0 1px var(--accent), 0 4px 16px rgba(0, 0, 0, 0.35);
}
/* 兜底：自定义节点经 slot 渲染时 node.selected 可能不更新，以 vue-flow 包装类为准 */
:global(.vue-flow__node.selected) .ncard {
  border-color: var(--accent); box-shadow: 0 0 0 1px var(--accent), 0 4px 16px rgba(0, 0, 0, 0.35);
}
.nhead {
  display: flex; align-items: center; gap: 6px;
  padding: 7px 9px 5px; font-weight: 600;
}
.nico { font-size: 13px; flex: none; }
.ntitle {
  flex: 1; min-width: 0;
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
.dot { width: 8px; height: 8px; border-radius: 50%; flex: none; }
.nbody { padding: 0 9px 6px; color: var(--ink-dim); }
.nbody .pv { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.nfoot {
  padding: 2px 9px 6px; display: flex; align-items: center; gap: 6px;
  color: var(--ink-dim); font-size: 11px;
}
.nports {
  display: flex; align-items: center; gap: 8px;
  padding: 4px 9px 6px; border-top: 1px dashed var(--line);
}
.nports .pl { font-size: 10px; }
.nports .sp { flex: 1; }
.bar { flex: 1; height: 4px; border-radius: 2px; background: #10141a; overflow: hidden; }
.bar i { display: block; height: 100%; background: var(--accent); }
.nres {
  color: var(--ink); font-size: 11px; line-height: 1.45;
  padding: 0 9px 5px; max-height: 88px; overflow: hidden;
  display: -webkit-box; -webkit-line-clamp: 5; -webkit-box-orient: vertical;
  white-space: pre-wrap; word-break: break-word;
}
.nerr { color: var(--bad); font-size: 11px; padding: 0 9px 4px; word-break: break-all; }
</style>
