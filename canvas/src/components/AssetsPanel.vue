<script setup>
// 资产面板：本会话内运行产出的资产（node.succeeded 事件累积）；点击预览/打开。
// 说明：API 契约暂无"按图列出历史资产"的路由，重启后历史资产不可枚举（G2 备忘）。
import { ref } from 'vue'
import { api } from '../lib/api'
import { KIND_COLOR } from '../lib/registry'

const props = defineProps({
  assets: { type: Array, required: true }, // {asset_id, kind, node_id, ts}
})
const emit = defineEmits(['toast'])

const preview = ref(null) // {asset_id, kind, url, text?}

async function open(a) {
  preview.value = { ...a, url: api.assetUrl(a.asset_id), text: '' }
  if (a.kind === 'text') {
    try {
      const res = await fetch(preview.value.url, { credentials: 'same-origin' })
      preview.value.text = await res.text()
    } catch (e) {
      emit('toast', { type: 'bad', text: '资产读取失败：' + e.message })
    }
  } else if (a.kind === 'asset') {
    window.open(preview.value.url, '_blank')
  }
}
</script>

<template>
  <div>
    <div v-if="!assets.length" class="empty">暂无资产。运行画布后，成功节点的产物会出现在这里。</div>
    <div v-for="a in assets" :key="a.asset_id + (a.ts || '')" class="asset-item" @click="open(a)">
      <img v-if="a.kind === 'image'" class="thumb" :src="api.assetUrl(a.asset_id)" alt="" />
      <span v-else class="thumb" :style="{ background: KIND_COLOR[a.kind], opacity: 0.35 }"></span>
      <div class="meta">
        <div class="t">{{ a.kind }} · {{ a.asset_id.slice(0, 14) }}…</div>
        <div class="s">节点 {{ a.node_id?.slice(5, 13) }}{{ a.ts ? ' · ' + a.ts : '' }}</div>
      </div>
    </div>

    <template v-if="preview">
      <hr style="border-color: var(--line)" />
      <div class="meta s" style="color: var(--ink-dim); font-size: 11px; margin-bottom: 4px">
        {{ preview.kind }} · {{ preview.asset_id }}
        <a :href="preview.url" target="_blank" style="color: var(--accent); margin-left: 8px">新窗口打开</a>
      </div>
      <img v-if="preview.kind === 'image'" class="preview-img" :src="preview.url" alt="" />
      <video v-else-if="preview.kind === 'video'" class="preview-video" :src="preview.url" controls></video>
      <audio v-else-if="preview.kind === 'audio'" class="preview-audio" :src="preview.url" controls></audio>
      <pre v-else-if="preview.kind === 'text'" class="preview-text">{{ preview.text }}</pre>
    </template>
  </div>
</template>
