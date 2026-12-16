<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'

const props = defineProps({
  version: { type: String, default: '' },
  title: { type: String, default: '未命名画布' },
  sideVisible: { type: Boolean, default: true },
  libraryVisible: { type: Boolean, default: true },
})
const emit = defineEmits([
  'new-canvas', 'open', 'save', 'import-seven', 'return-v6',
  'export', 'help', 'toggle-side', 'toggle-library',
])

const menuOpen = ref(false)
const maximized = ref(false)
let offMax = null
const api = () => window.v6desktop || null

function minimize() { api()?.minimize?.() }
function close() { api()?.close?.() }
async function toggleMax() {
  const r = await api()?.toggleMaximize?.()
  if (typeof r === 'boolean') maximized.value = r
}
function openData() { api()?.openDataDir?.() }
function act(name) {
  menuOpen.value = false
  if (name === 'minimize') return minimize()
  if (name === 'close') return close()
  emit(name)
}
function onDragDblClick() { toggleMax() }

onMounted(async () => {
  const r = await api()?.isMaximized?.()
  if (typeof r === 'boolean') maximized.value = r
  offMax = api()?.onMaximized?.((v) => { maximized.value = !!v })
})
onBeforeUnmount(() => { if (typeof offMax === 'function') offMax() })
</script>

<template>
  <header class="dtb" @dblclick.stop="onDragDblClick">
    <div class="dtb-left">
      <button class="dtb-ico" title="打开数据目录" @click.stop="openData">
        <svg viewBox="0 0 24 24"><path d="M3 7a2 2 0 0 1 2-2h5l2 2h7a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z"/></svg>
      </button>
      <span class="dtb-brand">V6-B 画布</span>
      <span v-if="version" class="dtb-ver">{{ version }}</span>
      <span class="dtb-title">{{ title || '未命名画布' }}</span>
      <div class="dtb-menu-wrap">
        <button class="dtb-ico" title="菜单" @click.stop="menuOpen = !menuOpen">···</button>
        <div v-if="menuOpen" class="dtb-menu" @click.stop>
          <button @click="act('new-canvas')">新建画布</button>
          <button @click="act('open')">打开画布</button>
          <button @click="act('save')">保存画布</button>
          <button @click="act('import-seven')">导入七步项目</button>
          <button @click="act('export')">导出画布 JSON</button>
          <button @click="act('help')">帮助 / 环境报告</button>
          <button @click="act('return-v6')">返回 V6</button>
        </div>
      </div>
    </div>

    <div class="dtb-right">
      <button class="dtb-ico" title="打开数据目录" @click.stop="openData">
        <svg viewBox="0 0 24 24"><path d="M3 7a2 2 0 0 1 2-2h5l2 2h7a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z"/></svg>
      </button>
      <button class="dtb-ico" title="导出画布 JSON" @click.stop="emit('export')">
        <svg viewBox="0 0 24 24"><path d="M12 16V4m0 0 4 4m-4-4L8 8"/><path d="M4 15v4a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-4"/></svg>
      </button>
      <button class="dtb-ico" title="帮助 / 环境报告" @click.stop="emit('help')">
        <svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="M9.5 9a2.5 2.5 0 1 1 3.5 2.3c-.7.4-1 .9-1 1.7"/><path d="M12 17h.01"/></svg>
      </button>
      <button class="dtb-ico" :class="{ on: sideVisible }" title="属性面板" @click.stop="emit('toggle-side')">
        <svg viewBox="0 0 24 24"><rect x="3" y="4" width="18" height="16" rx="2"/><path d="M15 4v16"/></svg>
      </button>
      <button class="dtb-ico" :class="{ on: libraryVisible }" title="节点库" @click.stop="emit('toggle-library')">
        <svg viewBox="0 0 24 24"><rect x="3" y="4" width="18" height="16" rx="2"/><path d="M9 4v16"/></svg>
      </button>
      <span class="dtb-sep"></span>
      <button class="dtb-win" title="最小化" @click.stop="minimize">
        <svg viewBox="0 0 24 24"><path d="M5 12h14"/></svg>
      </button>
      <button class="dtb-win" :title="maximized ? '还原' : '最大化'" @click.stop="toggleMax">
        <svg v-if="!maximized" viewBox="0 0 24 24"><rect x="5" y="5" width="14" height="14" rx="1"/></svg>
        <svg v-else viewBox="0 0 24 24"><rect x="4" y="8" width="12" height="12" rx="1"/><path d="M8 8V4h12v12h-4"/></svg>
      </button>
      <button class="dtb-win close" title="关闭" @click.stop="close">
        <svg viewBox="0 0 24 24"><path d="m6 6 12 12M18 6 6 18"/></svg>
      </button>
    </div>
  </header>
</template>

<style scoped>
.dtb {
  height: 40px; flex: none; display: flex; align-items: center;
  background: #0B0F1A; color: #E8EDF8;
  border-bottom: 1px solid #1E2633;
  -webkit-app-region: drag; user-select: none;
}
.dtb-left { display: flex; align-items: center; gap: 8px; min-width: 0; padding-left: 10px; }
.dtb-right { display: flex; align-items: center; gap: 2px; margin-left: auto; padding-right: 2px; }
.dtb-brand { font-size: 12px; font-weight: 700; letter-spacing: .02em; white-space: nowrap; }
.dtb-ver { font-size: 10px; color: #7E8AA0; white-space: nowrap; }
.dtb-title { font-size: 11px; color: #7E8AA0; max-width: 260px; overflow: hidden;
  text-overflow: ellipsis; white-space: nowrap; padding-left: 8px; }
.dtb-ico, .dtb-win {
  -webkit-app-region: no-drag;
  display: inline-flex; align-items: center; justify-content: center;
  width: 30px; height: 28px; border: 0; border-radius: 6px;
  background: transparent; color: #A9B4C6; cursor: pointer;
}
.dtb-ico:hover, .dtb-win:hover { background: #1A2230; color: #E8EDF8; }
.dtb-ico.on { color: #6EA0FF; }
.dtb-win { width: 38px; border-radius: 0; color: #C6D0E0; }
.dtb-win.close:hover { background: #C42B1C; color: #fff; }
.dtb-sep { width: 1px; height: 18px; background: #1E2633; margin: 0 4px; }
.dtb svg { width: 15px; height: 15px; fill: none; stroke: currentColor;
  stroke-width: 1.7; stroke-linecap: round; stroke-linejoin: round; }
.dtb-menu-wrap { position: relative; -webkit-app-region: no-drag; }
.dtb-menu {
  position: absolute; top: 28px; left: 0; z-index: 200;
  min-width: 160px; padding: 5px; border-radius: 8px;
  background: #151C29; border: 1px solid #263247; box-shadow: 0 12px 30px rgba(0,0,0,.4);
}
.dtb-menu button {
  display: block; width: 100%; text-align: left; border: 0; background: transparent;
  color: #C6D0E0; padding: 7px 10px; border-radius: 6px; font-size: 12px; cursor: pointer;
}
.dtb-menu button:hover { background: #1E2A3D; color: #fff; }
</style>
