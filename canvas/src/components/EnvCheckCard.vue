<script setup>
// 本地环境体检卡片（B2-D D1，画布右上角抽屉内；列表化布局 v3；A16 语义修正）。
// 数据源二选一（canLive 时 ehead 最左侧切换，默认示例数据，synthetic 行为与此前完全一致）：
//   synthetic：GET /api/desktop/env/report/latest?fixture=<基线>（合成 fixtures，只读）；
//   live：GET /api/desktop/env/report/live?summary=1（真实检测：本机只读探测 +
//         示例基线 × 真实环境，由后端聚合；需 V6B_DESKTOP_ENV=1 且 V6B_DESKTOP_LIVE=1）。
// 前端自身不做任何真实探测：live 数据同样全部来自后端只读采集，界面标注「真实检测（本机）」。
// 语义（A16）：「示例基线 N/M」统计的是固定 5 条示例工作流的检测结果——
//   示例基线 ≠ 当前机器能力，≠ 当前画布可运行性；当前画布用下方「检测当前画布」。
// live 入口（A16 B）：仅「桌面壳/本地构建」（VITE_V6B_DESKTOP=1，见 .env.desktop）
//   且后端 /api/desktop/env/capabilities 报 live=true 时显示切换；Web 构建（8507/5173）
//   只显示示例基线，不显示真实检测切换（构建模式判定 + 接口能力判定，不做端口嗅探）。
// 当前画布检测（A16 C）：GET /api/canvas/graphs/{id}/env-check（只读）；
//   Web 返回结构判定（节点类型 + 视频模式×端口连线），桌面 live 环境追加真实
//   节点/模型判定；响应不含 GPU/路径/Key 等主机配置。
// 布局（Owner 反馈：排列乱 → 列表化）：
//   顶部仅一行摘要：数据源 · 总状态 · 示例基线 N/M · 标签 · 重新体检 · 完整报告 · 收起；
//   其下「当前画布」独立一行（与示例基线不混排）；
//   基线为固定列表格：示例基线 | 结果 | 缺节点 | 缺模型 | 操作；行点击展开该基线详情；
//   支持筛选（全部/基线可运行/基线有缺失）与基线名搜索。
import { ref, computed, watch, onMounted, onBeforeUnmount } from 'vue'
import { OVERALL_TEXT, fetchEnvSummary } from '../lib/envReport'
import { fetchLiveSummary } from '../lib/envLive'
import { DESKTOP_BUILD, fetchEnvCaps } from '../lib/envCaps'
import { fetchCanvasCheck, canvasVerdict } from '../lib/canvasCheck'
import { fetchCloudCheck } from '../lib/cloudCheck'

const props = defineProps({
  // 当前画布 graph id（App.vue 传入；空串 = 尚未保存，不可检测）。
  graphId: { type: String, default: '' },
})

const emit = defineEmits(['summary'])

const loading = ref(true)
const notEnabled = ref(false)
const authNeeded = ref(false)
const errorMsg = ref('')
const summary = ref(null)
const collapsed = ref(false)
const source = ref('synthetic')   // 数据源：synthetic=示例数据 | live=真实检测（本机）
const busyMsg = ref('')           // live 并发忙（429）可读提示
const canLive = ref(false)        // live 切换可见性：桌面构建 且 后端 live 双 flag 开启
const loginUrl = import.meta.env.VITE_LOGIN_URL
  || (location.port === '5173'
    ? 'http://' + location.hostname + ':8507/login'
    : '/login')
const reportUrl = '/env-report.html'

// 使用方式（桌面端）：local=单机本机环境优先；cloud=云端连接优先。
// 仅影响自检入口的默认动作与提示，不隐藏另一侧的检测结果。
const usageMode = ref(localStorage.getItem('v6b-usage-mode') === 'cloud' ? 'cloud' : 'local')

// 云端连接检测（V6 主站 / API 中转站探活；桌面构建才显示）。
const cloudRes = ref(null)
const cloudLoading = ref(false)
const cloudMsg = ref('')
const CLOUD_TEXT = { ok: '云端可用', degraded: '部分可用', down: '云端不可达' }

function setUsageMode(mode) {
  usageMode.value = mode === 'cloud' ? 'cloud' : 'local'
  try { localStorage.setItem('v6b-usage-mode', usageMode.value) } catch (e) {}
  if (usageMode.value === 'cloud') checkCloud()
}

async function checkCloud() {
  cloudLoading.value = true
  cloudMsg.value = ''
  try {
    const r = await fetchCloudCheck()
    if (r.state === 'authNeeded') {
      cloudRes.value = null
      cloudMsg.value = '需要登录 V6 后才能检测云端连接。'
    } else if (r.state === 'error') {
      cloudRes.value = null
      cloudMsg.value = '云端检测失败：' + (r.message || '未知错误')
    } else {
      cloudRes.value = r
    }
  } finally {
    cloudLoading.value = false
  }
}

const overall = computed(() => {
  if (usageMode.value === 'cloud') {
    if (!cloudRes.value) return cloudLoading.value ? '云端检测中' : '云端未检测'
    return CLOUD_TEXT[cloudRes.value.overall] || cloudRes.value.overall
  }
  return summary.value ? (OVERALL_TEXT[summary.value.worst] || summary.value.worst) : ''
})
const overallClass = computed(() => {
  if (usageMode.value === 'cloud') {
    if (!cloudRes.value) return 'dim'
    return cloudRes.value.overall === 'ok' ? 'ok'
      : (cloudRes.value.overall === 'down' ? 'bad' : 'warn')
  }
  return summary.value ? summary.value.worst : ''
})

async function load() {
  loading.value = true
  notEnabled.value = false
  authNeeded.value = false
  busyMsg.value = ''
  errorMsg.value = ''
  try {
    const s = await fetchEnvSummary()
    if (s.state === 'notEnabled') { notEnabled.value = true; summary.value = null }
    else if (s.state === 'authNeeded') { authNeeded.value = true; summary.value = null }
    else summary.value = s
  } catch (e) {
    errorMsg.value = (e && e.message) || String(e)
    summary.value = null
  } finally {
    loading.value = false
    emit('summary', summary.value)
  }
}

// 真实检测（live）：GET /api/desktop/env/report/live?summary=1（后端本机只读聚合）。
// 状态机：loading → 成功（复用下方基线表格）/ 未启用 / 需登录 / 并发忙 / 出错；
// 无论结果如何都向 App 回传 null（运行前提示仍基于示例数据，见 App.vue）。
async function loadLive() {
  loading.value = true
  notEnabled.value = false
  authNeeded.value = false
  busyMsg.value = ''
  errorMsg.value = ''
  summary.value = null
  try {
    const s = await fetchLiveSummary()
    if (s.notEnabled) { notEnabled.value = true; summary.value = null }
    else if (s.authNeeded) { authNeeded.value = true; summary.value = null }
    else if (s.busy) { busyMsg.value = s.message; summary.value = null }
    else summary.value = s
  } catch (e) {
    errorMsg.value = (e && e.message) || String(e)
    summary.value = null
  } finally {
    loading.value = false
    emit('summary', null)
  }
}

// 重新体检：synthetic 重新拉取同一组合成报告（不做真实探测）；
// live 重新执行真实检测（本机只读，不安装不下载）。
function recheck() { source.value === 'live' ? loadLive() : load() }

// 数据源切换：各自独立加载，loading 期间下拉禁用避免竞态。
function onSourceChange() { source.value === 'live' ? loadLive() : load() }

// 查看完整报告：跳转独立报告页（默认基线）；各基线操作列链接带 ?fixture= 直达。
// live 模式下报告页同样以真实检测打开（?source=live 直达），保持数据源一致。
function reportHref(key) {
  if (source.value !== 'live') return reportUrl + (key ? '?fixture=' + encodeURIComponent(key) : '')
  return reportUrl + (key ? '?fixture=' + encodeURIComponent(key) + '&source=live' : '?source=live')
}
function openReport() {
  window.open(reportHref(''), '_blank', 'noopener')
}

function openReportFor(key) {
  window.open(reportHref(key), '_blank', 'noopener')
}

// ---- 列表筛选 / 搜索 / 详情展开 ----
const filter = ref('all')        // all | runnable | missing
const keyword = ref('')
const expanded = ref('')         // 当前展开详情的基线 fixture key

const rows = computed(() => {
  if (!summary.value) return []
  let items = summary.value.items
  if (filter.value === 'runnable') items = items.filter(it => it.readiness.text === '可运行')
  else if (filter.value === 'missing') items = items.filter(it => it.readiness.text !== '可运行')
  const kw = keyword.value.trim().toLowerCase()
  if (kw) {
    items = items.filter(it =>
      it.label.toLowerCase().includes(kw) || it.fixture.toLowerCase().includes(kw))
  }
  return items
})

function toggleDetail(key) {
  expanded.value = expanded.value === key ? '' : key
}

// 展开详情：全部取自该基线报告字段（示例/真实同 schema，仅文案，不执行任何操作）。
function detailOf(item) {
  const r = item.report || {}
  const missingModels = []
  for (const [cat, entries] of Object.entries(r.models || {})) {
    for (const [name, v] of Object.entries(entries || {})) {
      if (v && v.status === 'missing') missingModels.push(cat + ' / ' + name)
    }
  }
  const c = r.comfy || {}
  const g = r.gpu || {}
  return {
    comfy: c.reachable
      ? '可访问 · ' + (c.systemStats?.system?.comfyui_version || '版本未知')
      : (c.reason || '不可访问'),
    gpu: (g.devices || []).join('、') || g.vendor || '—',
    missingNodes: (r.nodes?.missing || []).map(m => m.classType),
    missingModels,
    actions: (r.actions || []).length,
  }
}

// ---- 当前画布检测（A16 C；与上方示例基线互不混用） ----
const ccLoading = ref(false)
const canvasRes = ref(null)      // env-check 响应（结构判定 [+ 桌面 live 节点/模型判定]）
const ccMsg = ref('')            // 可读说明：结果 message / 降级原因 / 错误

const canvasVerdictView = computed(() =>
  canvasRes.value ? canvasVerdict(canvasRes.value) : null)
const canvasMissingModels = computed(() => {
  const out = []
  for (const m of canvasRes.value?.models?.missing || []) {
    out.push((m.category ? m.category + ' / ' : '') + m.name)
  }
  return out
})
const canvasMissingNodes = computed(() =>
  (canvasRes.value?.nodesLive?.missing || []))

// 画布切换/保存出新 id：旧结果作废（避免把上一张图的结论挂在新画布上）。
watch(() => props.graphId, () => { canvasRes.value = null; ccMsg.value = '' })

// 只读检测当前画布：后端读图结构（+桌面 live 时工作流×ComfyUI 判定），
// 不执行任何节点、不安装不下载；Web 响应不含任何主机配置。
async function checkCanvas() {
  if (!props.graphId || ccLoading.value) return
  ccLoading.value = true
  try {
    const r = await fetchCanvasCheck(props.graphId)
    if (r.authNeeded) { canvasRes.value = null; ccMsg.value = '需要登录（V6 账号会话）' }
    else if (r.notFound) { canvasRes.value = null; ccMsg.value = '画布不存在或已删除' }
    else {
      canvasRes.value = r.report
      ccMsg.value = r.report.message || ''
    }
  } catch (e) {
    canvasRes.value = null
    ccMsg.value = '检测失败：' + ((e && e.message) || String(e))
  } finally {
    ccLoading.value = false
  }
}

function onModeChange(e) {
  const m = e && e.detail === 'cloud' ? 'cloud' : 'local'
  usageMode.value = m
  if (m === 'cloud') checkCloud()
  else load()
}

onMounted(() => {
  window.addEventListener('v6b-mode-change', onModeChange)
  load()
  // live 入口探测（桌面构建才发请求；capabilities 只回布尔，零探测零主机信息）。
  if (DESKTOP_BUILD) {
    fetchEnvCaps().then(caps => {
      canLive.value = !!caps.live
      if (!canLive.value && source.value === 'live') { source.value = 'synthetic'; load() }
    }).catch(() => { canLive.value = false })
    checkCloud()
  }
})

onBeforeUnmount(() => window.removeEventListener('v6b-mode-change', onModeChange))
</script>

<template>
  <!-- 未启用 / 未登录：单行列表化提示，不占首屏（live 可用时保留数据源切换以便切回） -->
  <section v-if="notEnabled" class="envcard slim">
    <select v-if="canLive" class="src-toggle" v-model="source"
            aria-label="数据源" @change="onSourceChange">
      <option value="synthetic">示例数据</option>
      <option value="live">真实检测</option>
    </select>
    <span class="t">本地环境体检</span>
    <span class="tag">未启用</span>
    <span v-if="source === 'live'" class="hint">真实检测未启用：需同时设置 <code>V6B_DESKTOP_ENV=1</code> 与 <code>V6B_DESKTOP_LIVE=1</code></span>
    <span v-else class="hint">设置 <code>V6B_DESKTOP_ENV=1</code> 并重启开发服务后，此处展示示例基线列表（示例数据）。</span>
  </section>
  <section v-else-if="authNeeded" class="envcard slim">
    <select v-if="canLive" class="src-toggle" v-model="source"
            aria-label="数据源" @change="onSourceChange">
      <option value="synthetic">示例数据</option>
      <option value="live">真实检测</option>
    </select>
    <span class="t">本地环境体检</span>
    <span class="tag">需要登录</span>
    <span class="hint">报告接口使用 V6 账号会话。<a :href="loginUrl" target="_blank">打开登录页</a></span>
  </section>

  <section v-else class="envcard">
    <!-- 顶部唯一一行摘要（canLive 时最左侧为数据源切换：示例数据 / 真实检测） -->
    <header class="ehead">
      <select v-if="canLive" class="src-toggle" v-model="source" aria-label="数据源"
              :disabled="loading" @change="onSourceChange">
        <option value="synthetic">示例数据</option>
        <option value="live">真实检测</option>
      </select>
      <span class="overall" :class="overallClass">总状态：{{ overall }}</span>
      <template v-if="summary">
        <span class="stat" :class="summary.runnable === summary.total ? 'ok' : 'warn'"
              title="固定 5 条示例工作流 × 本机环境的检测结果；示例基线 ≠ 当前机器能力，≠ 当前画布">
          {{ usageMode === 'cloud' ? '本机示例基线' : '示例基线' }} {{ summary.runnable }}/{{ summary.total }}
        </span>
      </template>
      <span v-if="usageMode === 'cloud' && cloudRes" class="stat"
            :class="cloudRes.overall === 'ok' ? 'ok' : (cloudRes.overall === 'down' ? 'bad' : 'warn')">
        云端 {{ cloudRes.targets.filter(t => t.reachable).length }}/{{ cloudRes.targets.length }}
      </span>
      <span v-if="loading" class="stat dim">{{ source === 'live' ? '真实检测中…' : '体检中…' }}</span>
      <span v-if="source === 'synthetic'" class="tag">示例基线（合成）</span>
      <span v-else-if="summary && summary.cache === 'hit'" class="tag">真实检测（本机）（≤60s 缓存）</span>
      <span v-else-if="summary" class="tag">真实检测（本机）</span>
      <span class="spacer"></span>
      <button @click.stop="recheck" :disabled="loading"
              :title="source === 'live' ? '重新执行真实检测（本机只读）' : '重新拉取示例基线报告（不做真实探测）'">↻ 重新体检</button>
      <button class="primary" @click.stop="openReport" :disabled="!summary">完整报告</button>
      <button class="ghost" @click.stop="collapsed = !collapsed">{{ collapsed ? '展开 ▾' : '收起 ▴' }}</button>
    </header>

    <div v-if="DESKTOP_BUILD" class="modebar">
      <span class="mode-label">使用方式</span>
      <div class="seg" role="group" aria-label="使用方式">
        <button :class="{ active: usageMode === 'local' }" @click.stop="setUsageMode('local')">
          单机模式
        </button>
        <button :class="{ active: usageMode === 'cloud' }" @click.stop="setUsageMode('cloud')">
          云模式
        </button>
      </div>
      <span class="hint">
        {{ usageMode === 'cloud'
          ? '云模式：优先检测 V6 主站 / API 中转站连接；本机环境仍可查看。'
          : '单机模式：优先检测本机 GPU / ComfyUI / 模型；云端连接仍可检测。' }}
      </span>
    </div>

    <div v-if="errorMsg" class="ebody">
      <div class="hint bad-text">体检加载失败：{{ errorMsg }}</div>
      <button @click="recheck">重试</button>
    </div>

    <!-- live 并发忙（429）：后端已有真实检测在跑，可读提示 + 重试 -->
    <div v-else-if="busyMsg" class="ebody">
      <div class="hint">{{ busyMsg }}</div>
      <button @click="recheck">重试</button>
    </div>

    <div v-else-if="!collapsed && summary" class="ebody">
      <!-- 当前画布（A16 C）：独立分区，与示例基线不混排 -->
      <div class="cc">
        <div class="cc-row">
          <span class="cc-t">当前画布</span>
          <template v-if="canvasRes">
            <span class="res" :class="canvasVerdictView.cls">{{ canvasVerdictView.text }}</span>
            <span class="cc-dim">
              {{ canvasRes.nodes.total }} 节点 ·
              缺连线 {{ canvasRes.structure.missingPorts }} ·
              缺模型 {{ canvasRes.missing.models }}
            </span>
          </template>
          <span v-if="ccLoading" class="stat dim">检测中…</span>
          <span class="spacer"></span>
          <button class="link" :disabled="ccLoading || !graphId"
                  :title="graphId ? '只读检查当前画布：节点类型 + 视频模式×端口连线（桌面端另含真实节点/模型判定）'
                                  : '画布尚未保存，保存后可检测'"
                  @click.stop="checkCanvas">检测当前画布</button>
        </div>
        <div v-if="!graphId" class="hint">画布尚未保存：先保存画布，再检测（示例基线与本画布互不代表）。</div>
        <div v-if="ccMsg" class="hint">{{ ccMsg }}</div>
        <div v-if="canvasRes && canvasMissingNodes.length" class="hint bad-text">
          缺失节点（ComfyUI）：{{ canvasMissingNodes.join('、') }}
        </div>
        <div v-if="canvasRes && canvasMissingModels.length" class="hint bad-text">
          缺失模型/素材：{{ canvasMissingModels.join('、') }}
        </div>
      </div>

      <!-- 云端连接（桌面端）：V6 主站 / API 中转站只读探活，不提交任务、不读取凭据 -->
      <div v-if="DESKTOP_BUILD" class="cc cloud">
        <div class="cc-row">
          <span class="cc-t">云端连接</span>
          <span v-if="cloudRes" class="res"
                :class="cloudRes.overall === 'ok' ? 'ok' : (cloudRes.overall === 'down' ? 'bad' : 'warn')">
            {{ CLOUD_TEXT[cloudRes.overall] || cloudRes.overall }}
          </span>
          <span v-if="cloudLoading" class="stat dim">检测中…</span>
          <span class="spacer"></span>
          <button class="link" :disabled="cloudLoading" @click.stop="checkCloud">检测云端</button>
        </div>
        <div v-if="cloudMsg" class="hint">{{ cloudMsg }}</div>
        <div v-if="cloudRes" class="cloud-rows">
          <div v-for="t in cloudRes.targets" :key="t.key" class="cloud-row">
            <span class="cloud-name">{{ t.label }}</span>
            <span class="res" :class="t.reachable ? 'ok' : 'bad'">
              {{ t.reachable ? '可达' : (t.error || '不可达') }}
            </span>
            <span class="cc-dim">{{ t.status || '—' }} · {{ t.latency_ms }}ms</span>
          </div>
        </div>
      </div>

      <!-- 筛选 + 搜索 -->
      <div class="toolbar">
        <div class="seg" role="group" aria-label="示例基线筛选">
          <button :class="{ active: filter === 'all' }" @click="filter = 'all'">
            全部 {{ summary.total }}
          </button>
          <button :class="{ active: filter === 'runnable' }" @click="filter = 'runnable'">
            基线可运行 {{ summary.runnable }}
          </button>
          <button :class="{ active: filter === 'missing' }" @click="filter = 'missing'">
            基线有缺失 {{ summary.total - summary.runnable }}
          </button>
        </div>
        <input v-model="keyword" class="search" type="search" placeholder="搜索基线名…" />
      </div>

      <!-- 基线列表：固定列，行点击展开详情 -->
      <table class="env-table">
        <thead>
          <tr>
            <th>示例基线</th><th>结果</th>
            <th class="num">缺节点</th><th class="num">缺模型</th>
            <th>操作</th>
          </tr>
        </thead>
        <tbody>
          <template v-for="it in rows" :key="it.fixture">
            <tr class="scene-row" :class="{ open: expanded === it.fixture }"
                @click="toggleDetail(it.fixture)">
              <td class="name">{{ it.label }}</td>
              <td><span class="res" :class="it.readiness.cls">{{ it.readiness.text }}</span></td>
              <td class="num" :class="{ 'bad-text': it.missing.nodes }">{{ it.missing.nodes }}</td>
              <td class="num" :class="{ 'bad-text': it.missing.models }">{{ it.missing.models }}</td>
              <td><button class="link" @click.stop="openReportFor(it.fixture)">完整报告 ↗</button></td>
            </tr>
            <tr v-if="expanded === it.fixture" class="detail-row">
              <td colspan="5">
                <div class="d-grid">
                  <div><span class="k">ComfyUI</span><span class="v">{{ detailOf(it).comfy }}</span></div>
                  <div><span class="k">GPU</span><span class="v">{{ detailOf(it).gpu }}</span></div>
                  <div>
                    <span class="k">缺失节点</span>
                    <span class="v">{{ detailOf(it).missingNodes.join('、') || '（无）' }}</span>
                  </div>
                  <div>
                    <span class="k">缺失模型/素材</span>
                    <span class="v">{{ detailOf(it).missingModels.join('、') || '（无）' }}</span>
                  </div>
                  <div>
                    <span class="k">建议操作</span>
                    <span class="v">{{ detailOf(it).actions }} 条（详见完整报告）</span>
                  </div>
                </div>
              </td>
            </tr>
          </template>
          <tr v-if="!rows.length">
            <td colspan="5" class="empty-row">（无匹配示例基线：调整筛选或搜索词）</td>
          </tr>
        </tbody>
      </table>

      <footer v-if="source === 'synthetic'" class="efoot">
        数据源：{{ summary.synthetic || '（合成 fixtures）' }} ·
        示例基线 N/M 是固定示例工作流的检测结果，≠ 当前机器能力、≠ 当前画布；
        「重新体检」仅重新加载示例报告，不做真实探测，不据此阻塞运行。
      </footer>
      <footer v-else class="efoot">
        数据源：真实检测：本机只读探测 + ComfyUI API（示例基线 × 本机真实环境；
        示例基线 ≠ 当前画布，当前画布请用上方「检测当前画布」）；不安装不下载，不据此阻塞运行。
      </footer>
    </div>
  </section>
</template>

<style scoped>
.envcard {
  flex: none;
  background: var(--panel);
  font-size: 12px;
}
.envcard.slim {
  display: flex; align-items: center; gap: 10px; flex-wrap: wrap;
  padding: 10px 12px; color: var(--ink-dim);
}
.ehead {
  display: flex; align-items: center; gap: 6px; flex-wrap: wrap;
  padding: 8px 12px; border-bottom: 1px solid var(--line);
  white-space: nowrap;
}
.ehead .overall { font-weight: 700; font-size: 12px; }
.ehead .overall.bad { color: var(--bad); }
.ehead .overall.warn { color: var(--warn); }
.ehead .overall.dim { color: var(--ink-dim); }
.ehead .overall.ok { color: var(--ok); }
.ehead .overall.warning, .ehead .overall.unknown { color: var(--warn); }
.ehead .overall.missing, .ehead .overall.blocked { color: var(--bad); }
.ehead button { padding: 4px 9px; }
/* 数据源切换（示例数据 / 真实检测）：与按钮行同高的窄下拉（仅 canLive 时渲染） */
.src-toggle { padding: 3px 6px; font-size: 12px; }
.stat { color: var(--ink-dim); }
.stat.ok { color: var(--ok); }
.stat.warn { color: var(--warn); }
.stat.dim { color: var(--ink-dim); }
.ebody { padding: 8px 12px 10px; }

/* 当前画布（A16 C）：独立分区，与示例基线表以边框隔开 */
.cc {
  border: 1px solid var(--line); border-radius: 6px;
  padding: 6px 10px; margin-bottom: 10px;
  display: flex; flex-direction: column; gap: 3px;
}
.cc-row { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.cc-t { font-weight: 700; }
.cc-dim { color: var(--ink-dim); font-variant-numeric: tabular-nums; }
.modebar { display: flex; align-items: center; gap: 8px; flex-wrap: wrap;
  padding: 7px 12px 0; }
.mode-label { font-size: 12px; color: var(--ink-dim); font-weight: 700; }
.cloud { border-color: color-mix(in srgb, var(--accent) 35%, var(--line)); }
.cloud-rows { display: flex; flex-direction: column; gap: 2px; }
.cloud-row { display: flex; align-items: center; gap: 10px; flex-wrap: wrap;
  font-size: 12px; padding: 2px 0; }
.cloud-name { min-width: 88px; font-weight: 600; }

/* 筛选 + 搜索 */
.toolbar { display: flex; align-items: center; gap: 8px; margin-bottom: 8px; }
.seg { display: flex; }
.seg button {
  border-radius: 0; border-right-width: 0; padding: 4px 10px; color: var(--ink-dim);
}
.seg button:first-child { border-radius: 6px 0 0 6px; }
.seg button:last-child { border-radius: 0 6px 6px 0; border-right-width: 1px; }
.seg button.active {
  background: var(--panel-2); color: var(--ink); border-color: var(--accent);
}
.search { width: 150px; flex: none; }

/* 基线表格：固定列、等行高、左对齐 */
.env-table { width: 100%; border-collapse: collapse; table-layout: fixed; }
.env-table th, .env-table td {
  border-bottom: 1px solid var(--line);
  padding: 7px 8px; text-align: left; vertical-align: middle;
  height: 30px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
.env-table th { color: var(--ink-dim); font-weight: 500; font-size: 11px; }
.env-table th.num, .env-table td.num { width: 64px; }
.env-table th:last-child, .env-table td:last-child { width: 96px; }
.scene-row { cursor: pointer; }
.scene-row:hover td, .scene-row.open td { background: var(--panel-2); }
.scene-row .name { font-weight: 600; }
.res.ok { color: var(--ok); }
.res.warn { color: var(--warn); }
.res.bad { color: var(--bad); }
.bad-text { color: var(--bad); }
.num { font-variant-numeric: tabular-nums; }
.empty-row { color: var(--ink-dim); text-align: center; }

/* 展开详情：两列 label/value 行 */
.detail-row td { background: var(--panel-2); }
.d-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 4px 16px; padding: 2px 0; }
.d-grid > div { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.d-grid .k { color: var(--ink-dim); margin-right: 8px; }
.d-grid .v { color: var(--ink); }

button.link {
  border: 0; background: transparent; color: var(--accent);
  padding: 0; font-size: 12px; white-space: nowrap;
}
button.link:hover { text-decoration: underline; }
button.link:disabled { color: var(--ink-dim); cursor: not-allowed; text-decoration: none; }
.efoot { color: var(--ink-dim); font-size: 11px; margin-top: 8px; }
.hint { color: var(--ink-dim); }
.tag {
  font-size: 11px; color: var(--warn);
  border: 1px dashed var(--warn); border-radius: 4px; padding: 0 6px;
  white-space: nowrap;
}
button.ghost { border-color: transparent; background: transparent; color: var(--ink-dim); }
.spacer { flex: 1; }
code { background: #10141a; border-radius: 4px; padding: 0 4px; }
a { color: var(--accent); }
</style>
