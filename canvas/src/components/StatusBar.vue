<script setup>
// 底部状态条（UI v2）：运行状态 / 计费 / 最近错误 / 估价，集中在画布下方，
// 不再以 chips 占据顶栏、不打断画布操作。
import { computed } from 'vue'

const props = defineProps({
  run: { type: Object, required: true },          // App 的 run reactive
  estimate: { type: Number, default: null },
  balance: { type: Number, default: null },
  lastError: { type: String, default: '' },       // 最近一次运行错误（node.failed / run.failed）
  ready: { type: Boolean, default: false },
})
const emit = defineEmits(['cancel'])

const TERMINAL = ['succeeded', 'failed', 'cancelled']

const STATUS_TEXT = {
  idle: '', queued: '排队中', running: '运行中', succeeded: '已完成',
  failed: '失败', cancelled: '已取消', '': '空闲',
}
const STATUS_CLS = {
  '': 'dim', queued: 'warn', running: 'run', succeeded: 'ok',
  failed: 'bad', cancelled: 'warn',
}

const active = computed(() => props.run.id && !TERMINAL.includes(props.run.status))
const statusText = computed(() => STATUS_TEXT[props.run.status] || '空闲')

// 计费摘要（口径与 v1 一致）：succeeded → 「X 分」；
// failed/cancelled 且 charged_total>0 → 明确标注部分计费 + 实扣/dry-run。
const chargeLabel = computed(() => {
  const r = props.run
  if (!r.chargedTotal) return ''
  if (r.partial) {
    return '已计费 ' + r.chargedTotal + ' 分（部分，'
      + (r.mode === 'charged' ? '实扣' : 'dry-run') + '）'
  }
  return r.chargedTotal + ' 分'
})

const modeLabel = computed(() =>
  props.run.mode ? (props.run.mode === 'charged' ? '实扣' : 'dry-run') : '')
</script>

<template>
  <footer class="statusbar">
    <span class="sb-dot" :class="STATUS_CLS[run.status] || 'dim'"></span>
    <span class="sb-item" :class="'sb-' + (STATUS_CLS[run.status] || 'dim')">{{ statusText }}</span>
    <span v-if="run.id" class="sb-item dim mono" :title="'运行 ' + run.id">
      {{ run.id.slice(0, 12) }}…
    </span>
    <span v-if="modeLabel && run.id" class="sb-item dim">{{ modeLabel }}</span>
    <span v-if="chargeLabel" class="sb-item"
          :class="run.partial ? 'sb-warn' : 'sb-ok'">{{ chargeLabel }}</span>
    <span v-if="active && run.estimate != null" class="sb-item dim">预估 {{ run.estimate }} 分</span>

    <span v-if="lastError" class="sb-err" :title="lastError">⚠ {{ lastError }}</span>

    <span class="spacer"></span>
    <span v-if="estimate != null" class="sb-item dim">
      当前预估 {{ estimate }} 分<template v-if="balance != null"> · 余额 {{ balance }}</template>
    </span>
    <button v-if="active" class="sb-cancel" @click="emit('cancel')">取消运行</button>
    <span class="sb-item dim hidden-sm">Ctrl+Z 撤销 · Del 删除选中</span>
  </footer>
</template>

<style scoped>
.statusbar {
  flex: none; height: 30px;
  display: flex; align-items: center; gap: 10px;
  padding: 0 12px; font-size: 12px;
  background: var(--panel); border-top: 1px solid var(--line);
  color: var(--ink-dim); white-space: nowrap; overflow: hidden;
}
.sb-dot { width: 8px; height: 8px; border-radius: 50%; flex: none; background: #55606c; }
.sb-dot.ok { background: var(--ok); }
.sb-dot.bad { background: var(--bad); }
.sb-dot.warn { background: var(--warn); }
.sb-dot.run { background: var(--accent); animation: pulse 1.2s infinite alternate; }
@keyframes pulse { from { opacity: 0.55; } to { opacity: 1; } }
.sb-item { color: var(--ink-dim); }
.sb-ok { color: var(--ok); }
.sb-warn { color: var(--warn); }
.sb-bad { color: var(--bad); }
.sb-run { color: var(--accent); }
.mono { font-family: Consolas, monospace; }
.sb-err {
  color: var(--bad); max-width: 42%;
  overflow: hidden; text-overflow: ellipsis;
}
.spacer { flex: 1; }
.sb-cancel {
  padding: 1px 10px; font-size: 11px;
  border-color: var(--bad); color: var(--bad); background: transparent;
}
@media (max-width: 980px) { .hidden-sm { display: none; } }
</style>
