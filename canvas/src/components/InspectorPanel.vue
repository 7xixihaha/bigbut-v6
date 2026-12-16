<script setup>
// 属性面板：选中节点的标题/参数编辑（规格来自 lib/registry PARAM_SPECS）+ 端口清单。
import { computed } from 'vue'
import { PARAM_SPECS, KIND_COLOR, KIND_LABEL } from '../lib/registry'

const props = defineProps({
  node: { type: Object, default: null },  // vue-flow 节点对象或 null
})
const emit = defineEmits(['param-commit', 'delete-node', 'run-node'])

const g = computed(() => props.node?.data?.g || {})
const d = computed(() => props.node?.data?.def || { inputs: [], outputs: [] })
const specs = computed(() => PARAM_SPECS[g.value.type] || [])

function numVal(v) {
  return (v === null || v === undefined || v === '') ? '' : v
}

function onInput(spec, ev) {
  let v = ev.target.value
  if (spec.type === 'number' && v !== '') v = Number(v)
  emit('param-commit', { key: spec.key, value: v })
}
</script>

<template>
  <div v-if="node" class="inspector">
    <div class="field">
      <label>节点标题</label>
      <input :value="g.title" maxlength="80"
             @change="ev => emit('param-commit', { key: '__title', value: ev.target.value })" />
    </div>
    <div class="field" v-for="s in specs" :key="s.key">
      <label>{{ s.label }}<span v-if="s.required" class="req">*</span></label>
      <select v-if="s.type === 'select'" :value="g.params?.[s.key] ?? ''"
              @change="onInput(s, $event)">
        <option v-for="o in s.options" :key="o" :value="o">{{ o || '（默认）' }}</option>
      </select>
      <textarea v-else-if="s.type === 'textarea'" :value="g.params?.[s.key] ?? ''"
                :maxlength="s.maxLength" @change="onInput(s, $event)"></textarea>
      <input v-else-if="s.type === 'number'" type="number" :value="numVal(g.params?.[s.key])"
             :min="s.min" :max="s.max" :step="s.step || 'any'"
             @change="onInput(s, $event)" />
      <input v-else type="text" :value="g.params?.[s.key] ?? ''"
             :maxlength="s.maxLength" :placeholder="s.placeholder || ''"
             @change="onInput(s, $event)" />
    </div>

    <div class="field">
      <label>输入端口</label>
      <div v-for="p in d.inputs" :key="p.id" class="pv-line">
        <span class="pdot" :style="{ background: KIND_COLOR[p.kind] }"></span>
        {{ p.label || KIND_LABEL[p.kind] }}
        <span class="dim">{{ p.kind }}{{ p.required ? ' · 必填' : '' }}{{ p.multi ? ' · 多线' : '' }}</span>
      </div>
      <div v-if="!d.inputs?.length" class="dim">无</div>
    </div>
    <div class="field">
      <label>输出端口</label>
      <div v-for="p in d.outputs" :key="p.id" class="pv-line">
        <span class="pdot" :style="{ background: KIND_COLOR[p.kind] }"></span>
        {{ p.label || KIND_LABEL[p.kind] }}
        <span class="dim">{{ p.kind }}</span>
      </div>
    </div>
    <button class="primary" @click="emit('run-node', node.id)">▶ 运行此节点</button>
    <button class="danger" @click="emit('delete-node')">删除该节点</button>
  </div>
  <div v-else class="empty">
    未选中节点。<br />点击左侧节点库添加，点击节点编辑参数，拖拽端口连线。
  </div>
</template>

<style scoped>
.pv-line { display: flex; align-items: center; gap: 6px; font-size: 12px; padding: 2px 0; }
.pdot { width: 8px; height: 8px; border-radius: 50%; display: inline-block; flex: none; }
.dim { color: var(--ink-dim); font-size: 11px; }
</style>
