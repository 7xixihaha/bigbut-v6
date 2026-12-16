<script setup>
// 左侧节点库（UI v2）：分类分组 + 搜索 + 可折叠。
// 节点类型仍以注册表（GET /api/canvas/node-types）为唯一事实源；
// 分类/图标/描述是纯前端展示层映射（clean-room，不引用 Toonflow 资产）。
import { ref, computed } from 'vue'
import { def, allTypes } from '../lib/registry'

const emit = defineEmits(['add'])

const props = defineProps({
  ready: { type: Boolean, default: false },
})

// 分类展示映射：type → { cat, icon, desc }（与后端五类一一对应）
const TYPE_META = {
  text: { cat: '文本', icon: '📝', desc: '剧本 / 提示词 / 文本改写' },
  image: { cat: '图像', icon: '🖼️', desc: '文生图 / 参考图重绘' },
  video: { cat: '视频', icon: '🎬', desc: 'T2V / I2V / 数字人等模式' },
  audio: { cat: '音频', icon: '🔊', desc: '台词配音 / 旁白' },
  asset: { cat: '资产', icon: '📎', desc: '引用已有资产产物' },
}
const CAT_ORDER = ['文本', '图像', '视频', '音频', '资产']

const collapsed = ref(false)
const query = ref('')

// items 依赖注册表（模块级非响应式）；显式引用 props.ready 触发重算——
// ready 在 loadRegistry() 完成后才翻 true，此时 allTypes() 才有数据。
const items = computed(() => {
  void props.ready
  return allTypes().map(t => {
    const meta = TYPE_META[t] || { cat: '其他', icon: '▫️', desc: '' }
    const d = def(t)
    return { type: t, title: d?.title || t, points: d?.points_default, ...meta }
  })
})

const groups = computed(() => {
  const q = query.value.trim().toLowerCase()
  const hit = items.value.filter(it =>
    !q || it.title.toLowerCase().includes(q) || it.type.includes(q)
      || it.desc.toLowerCase().includes(q))
  const out = []
  for (const cat of CAT_ORDER) {
    const list = hit.filter(it => it.cat === cat)
    if (list.length) out.push({ cat, list })
  }
  const rest = hit.filter(it => !CAT_ORDER.includes(it.cat))
  if (rest.length) out.push({ cat: '其他', list: rest })
  return out
})
</script>

<template>
  <aside class="nlib" :class="{ collapsed }">
    <header class="nl-head">
      <template v-if="!collapsed">
        <span class="nl-title">节点库</span>
        <button class="ghost icon" title="收起节点库" @click="collapsed = true">«</button>
      </template>
      <button v-else class="ghost icon" title="展开节点库" @click="collapsed = false">»</button>
    </header>

    <div v-if="!collapsed" class="nl-search">
      <input v-model="query" type="search" placeholder="搜索节点…" />
    </div>

    <div class="nl-body">
      <template v-if="!collapsed">
        <section v-for="g in groups" :key="g.cat" class="nl-group">
          <div class="nl-cat">{{ g.cat }}</div>
          <button v-for="it in g.list" :key="it.type" class="nl-card"
                  :disabled="!ready" @click="emit('add', it.type)">
            <span class="nl-ico" aria-hidden="true">{{ it.icon }}</span>
            <span class="nl-txt">
              <span class="nl-name">{{ it.title }}</span>
              <span class="nl-desc">{{ it.desc }}</span>
            </span>
            <span v-if="it.points != null" class="nl-pts">{{ it.points }}分</span>
          </button>
        </section>
        <div v-if="!groups.length" class="empty">没有匹配的节点</div>
      </template>

      <template v-else>
        <button v-for="it in items" :key="it.type" class="nl-rail"
                :disabled="!ready" :title="it.title + (it.desc ? '：' + it.desc : '')"
                @click="emit('add', it.type)">
          <span aria-hidden="true">{{ it.icon }}</span>
        </button>
      </template>
    </div>
  </aside>
</template>

<style scoped>
.nlib {
  width: 208px; flex: none; background: var(--panel);
  border-right: 1px solid var(--line);
  display: flex; flex-direction: column; min-height: 0;
  transition: width 0.15s ease;
}
.nlib.collapsed { width: 48px; }
.nl-head {
  display: flex; align-items: center; justify-content: space-between;
  padding: 10px 10px 6px; flex: none;
}
.nl-title { font-size: 12px; font-weight: 700; color: var(--ink); letter-spacing: 1px; }
.nl-search { padding: 0 10px 8px; flex: none; }
.nl-search input { font-size: 12px; padding: 5px 8px; }
.nl-body { flex: 1; overflow-y: auto; padding: 0 10px 12px; min-height: 0; }
.nl-group { margin-bottom: 10px; }
.nl-cat {
  font-size: 11px; color: var(--ink-dim); margin: 6px 2px 6px;
  letter-spacing: 1px;
}
.nl-card {
  width: 100%; display: flex; align-items: center; gap: 8px;
  padding: 7px 8px; margin-bottom: 6px; text-align: left;
  background: var(--panel-2); border: 1px solid var(--line); border-radius: 8px;
}
.nl-card:hover { border-color: var(--accent); transform: translateY(-1px); }
.nl-card:active { transform: none; }
.nl-ico { font-size: 15px; flex: none; }
.nl-txt { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 1px; }
.nl-name { font-size: 12px; color: var(--ink); font-weight: 600; }
.nl-desc {
  font-size: 11px; color: var(--ink-dim);
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
.nl-pts { font-size: 10px; color: var(--ink-dim); flex: none; }
.nl-rail {
  width: 28px; height: 28px; padding: 0; margin: 0 auto 6px;
  display: flex; align-items: center; justify-content: center;
  font-size: 15px; background: transparent; border-color: transparent;
}
.nl-rail:hover { border-color: var(--line); background: var(--panel-2); }
button.icon { padding: 2px 7px; font-size: 12px; }
</style>
