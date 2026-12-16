<script setup>
// V6-B 桌面环境检测报告页（B2-D D1；A16 语义修正）。
// 数据源二选一（canLive 时 bar 内切换，默认示例数据；URL ?source=live 直达真实检测）：
//   synthetic：GET /api/desktop/env/report/latest?fixture=<基线>（§五 schema，只读）；
//   live：GET /api/desktop/env/report/live?workflow=<基线>（真实检测：示例基线 ×
//         本机真实环境，后端只读聚合；需 V6B_DESKTOP_ENV=1 且 V6B_DESKTOP_LIVE=1）。
// live 入口（A16 B）：仅桌面壳/本地构建（VITE_V6B_DESKTOP=1）且后端
//   /api/desktop/env/capabilities 报 live=true 才显示切换；Web 环境只有示例基线。
// 语义（A16）：本页是「示例基线」检测——固定示例工作流 × 本机环境；
//   示例基线 ≠ 当前机器能力的完整结论，≠ 当前画布（画布检测在画布抽屉内）。
// 只展示检测结论与建议文案：本页不出现任何安装/下载执行按钮，不接前端真实探测。
import { ref, computed, onMounted } from 'vue'
import { fetchLiveReport } from '../src/lib/envLive'
import { DESKTOP_BUILD, fetchEnvCaps } from '../src/lib/envCaps'

// 基线下拉（与后端白名单一一对应，均为合成样本）
const FIXTURES = [
  { key: 'missing_node', label: '02 缺失节点（默认）' },
  { key: 'all_ok', label: '01 全部正常' },
  { key: 'missing_model', label: '03 缺失模型' },
  { key: 'api_unreachable', label: '04 API 不可达' },
  { key: 'unknown_dynamic', label: '05 动态节点无法判断' },
]
const OVERALL_TEXT = { ok: '正常', warning: '警告', missing: '存在缺失',
                       blocked: '受阻', unknown: '无法判断' }
const STATUS_TEXT = { ok: '正常', warning: '警告', missing: '缺失',
                      blocked: '受阻', unknown: '未知' }
const ACTION_TEXT = {
  'check-comfy': '建议：检查 ComfyUI 服务',
  'install-node': '建议：安装节点包',
  'download-model': '建议：下载模型文件',
  'inspect': '建议：人工核对',
}

const loading = ref(true)
const fixture = ref('missing_node')
const report = ref(null)
const notEnabled = ref(false)
const authNeeded = ref(false)
const errorMsg = ref('')
const source = ref('synthetic')   // 数据源：synthetic=示例数据 | live=真实检测（本机）
const canLive = ref(false)        // live 切换可见性：桌面构建 且 后端 live 双 flag 开启（A16 B）
const busyMsg = ref('')           // live 并发忙（429）可读提示
const cache = ref('')             // live 响应头 X-V6B-Live-Cache（'hit' 时标注 ≤60s 缓存）
const loginUrl = 'http://' + location.hostname + ':8505/login'

async function load() {
  loading.value = true
  notEnabled.value = false
  authNeeded.value = false
  errorMsg.value = ''
  busyMsg.value = ''
  cache.value = ''
  report.value = null
  try {
    if (source.value === 'live') {
      // 真实检测：示例工作流 × 本机真实环境（后端只读探测，不安装不下载）；
      // ComfyUI 不可达/超时仍 200（overall=blocked + 顶层 message 横幅）。
      const r = await fetchLiveReport(fixture.value)
      if (r.notEnabled) { notEnabled.value = true; return }
      if (r.authNeeded) { authNeeded.value = true; return }
      if (r.busy) { busyMsg.value = r.message; return }
      report.value = r.report
      cache.value = r.cache || ''
      return
    }
    const res = await fetch('/api/desktop/env/report/latest?fixture='
      + encodeURIComponent(fixture.value), { credentials: 'same-origin' })
    if (res.status === 404) { notEnabled.value = true; return }
    if (res.status === 401) { authNeeded.value = true; return }
    const data = await res.json().catch(() => ({}))
    if (!res.ok) { errorMsg.value = data.message || ('HTTP ' + res.status); return }
    report.value = data
  } catch (e) {
    errorMsg.value = (e && e.message) || String(e)
  } finally {
    loading.value = false
  }
}

function onFixtureChange() {
  // 同步到地址栏（可分享/刷新保持场景），失败不影响刷新数据
  try { history.replaceState(null, '', '?fixture=' + encodeURIComponent(fixture.value)) } catch { /* 忽略 */ }
  load()
}

function onSourceChange() {
  // 数据源切换：synthetic → 合成报告；live → 真实检测（各自独立加载）
  load()
}

// “导出 JSON”：纯客户端下载当前响应，不发新请求、不落服务端
function exportJson() {
  if (!report.value) return
  const blob = new Blob([JSON.stringify(report.value, null, 2)],
                        { type: 'application/json' })
  const a = document.createElement('a')
  a.href = URL.createObjectURL(blob)
  a.download = 'desktop-env-report-' + fixture.value + '.json'
  a.click()
  URL.revokeObjectURL(a.href)
}

// 明细表行：base / gpu / comfy 逐项；状态徽标取各块自身状态（缺失信息 → unknown）
const detailRows = computed(() => {
  const r = report.value
  if (!r) return []
  const b = r.base || {}
  const has = v => v !== null && v !== undefined && v !== ''
  const rows = []
  const push = (group, item, value, status, reason) =>
    rows.push({ group, item, value: has(value) ? String(value) : '—',
                status: status || (has(value) ? 'ok' : 'unknown'), reason })
  push('base', '操作系统', [b.os?.system, b.os?.release, b.os?.machine]
    .filter(has).join(' ') || null, 'ok', b.os?.platform)
  push('base', 'Python 版本', b.python?.version)
  push('base', 'CPU 逻辑核数', b.cpu?.logicalCores)
  push('base', '内存总量', has(b.memory?.totalGB) ? b.memory.totalGB + ' GB' : null)
  push('base', '当前盘剩余空间',
       has(b.disk?.currentDriveFreeGB) ? b.disk.currentDriveFreeGB + ' GB' : null)
  const gpu = r.gpu || {}
  push('gpu', 'GPU（nvidia-smi -L 查询）',
       (gpu.devices || []).join('；') || gpu.vendor || null,
       gpu.status || 'unknown', gpu.reason)
  const c = r.comfy || {}
  push('comfy', 'ComfyUI API（' + (c.base || '—') + '）',
       c.reachable
         ? ('可访问 · 版本 ' + (c.systemStats?.system?.comfyui_version || '未知')
            + ' · object_info 节点数 ' + (c.objectInfoNodeCount ?? 0))
         : (c.reason || '不可访问'),
       c.status || 'blocked')
  return rows
})

const groupLabels = { base: '基础环境（base）', gpu: 'GPU（gpu）',
                      comfy: 'ComfyUI（comfy）' }

// 缺失项清单：nodes.missing + models 内 status=missing 的模型/素材
const missingItems = computed(() => {
  const r = report.value
  if (!r) return []
  const out = (r.nodes?.missing || []).map(m => ({
    kind: '节点', name: m.classType, reason: m.reason || '' }))
  for (const [cat, entries] of Object.entries(r.models || {})) {
    for (const [name, v] of Object.entries(entries || {})) {
      if (v && v.status === 'missing') {
        out.push({ kind: '模型/' + cat, name, reason: v.reason || '' })
      }
    }
  }
  return out
})

// 概览计数（列表化）：固定指标列，与画布抽屉的表格风格一致。
const counts = computed(() => {
  const r = report.value
  if (!r) return []
  const missingModels = Object.values(r.models || {})
    .flatMap(entries => Object.values(entries || {}))
    .filter(v => v && v.status === 'missing').length
  return [
    { label: '已装节点', value: r.nodes?.installed?.length || 0 },
    { label: '缺失节点', value: r.nodes?.missing?.length || 0 },
    { label: '无法判断节点', value: r.nodes?.unknown?.length || 0 },
    { label: '缺失模型/素材', value: missingModels },
    { label: '建议操作', value: r.actions?.length || 0 },
  ]
})

onMounted(() => {
  // 支持 ?fixture= 直达（与后端白名单同名）；?source=live 直达真实检测
  //（仅桌面构建 + 后端 live 开启才生效，否则回落示例数据，A16 B）。
  // 桌面构建一律探测 live 能力（capabilities 只回布尔）→ bar 内显示切换；
  // Web 构建不发该请求、不渲染切换（只有示例基线）。
  const q = new URLSearchParams(location.search)
  const fq = q.get('fixture')
  if (fq && FIXTURES.some(f => f.key === fq)) fixture.value = fq
  const wantsLive = q.get('source') === 'live'
  if (DESKTOP_BUILD) {
    fetchEnvCaps().then(caps => {
      canLive.value = !!caps.live
      if (canLive.value && wantsLive) source.value = 'live'
      load()
    }).catch(() => { canLive.value = false; load() })
    return
  }
  load()
})
</script>

<template>
  <div class="page">
    <div class="bar">
      <a class="back" href="/" title="返回画布">← 画布</a>
      <strong style="font-size:14px">V6-B 桌面环境检测报告</strong>
      <span v-if="source === 'synthetic'" class="tag">示例基线（合成 fixtures）· 只读 · 不安装不下载</span>
      <span v-else class="tag">真实检测（本机）· 示例基线 × 真实环境 · 只读 · ≠ 当前画布</span>
      <span class="spacer"></span>
      <label v-if="canLive" class="muted">数据源
        <select v-model="source" class="src-toggle" aria-label="数据源"
                :disabled="loading" @change="onSourceChange">
          <option value="synthetic">示例数据</option>
          <option value="live">真实检测</option>
        </select>
      </label>
      <label class="muted">示例基线
        <select v-model="fixture" :disabled="loading" @change="onFixtureChange">
          <option v-for="f in FIXTURES" :key="f.key" :value="f.key">{{ f.label }}</option>
        </select>
      </label>
      <button class="primary" :disabled="!report" @click="exportJson">导出 JSON</button>
    </div>

    <div v-if="loading" class="card big-note">加载中…</div>

    <div v-else-if="notEnabled" class="card big-note">
      <template v-if="source === 'live'">
        <h3>真实检测未启用</h3>
        <p>需同时设置 <code>V6B_DESKTOP_ENV=1</code> 与 <code>V6B_DESKTOP_LIVE=1</code>
           并重启开发服务后，本页展示真实检测报告（本机只读，不安装不下载）。</p>
      </template>
      <template v-else>
        <h3>桌面环境检测未启用（V6B_DESKTOP_ENV）</h3>
        <p>该功能由独立开关控制：在开发服务环境设置 <code>V6B_DESKTOP_ENV=1</code>
           并重启后，本页展示示例基线报告（合成数据，不接真实 ComfyUI 扫描）。</p>
      </template>
    </div>

    <div v-else-if="authNeeded" class="card big-note">
      <h3>请先登录</h3>
      <p>报告接口使用 V6 账号会话。<a :href="loginUrl" target="_blank">打开登录页（127.0.0.1:8505）</a></p>
    </div>

    <div v-else-if="errorMsg" class="card big-note">
      <h3>加载失败</h3>
      <p>{{ errorMsg }}</p>
    </div>

    <div v-else-if="busyMsg" class="card big-note">
      <h3>真实检测进行中</h3>
      <p>{{ busyMsg }}</p>
      <button @click="load">重试</button>
    </div>

    <template v-else-if="report">
      <!-- blocked 横幅：live 检测 ComfyUI 不可达/超时仍 200（overall=blocked），顶层 message 为中文可读原因 -->
      <div v-if="report.message" class="live-banner"
           style="border:1px solid var(--bad); color:var(--bad); background:rgba(200,60,60,.08);
                  border-radius:10px; padding:10px 14px; margin-bottom:14px">
        {{ report.message }}
      </div>

      <!-- 总览卡 -->
      <div class="card">
        <h3>总览</h3>
        <div style="display:flex;align-items:center;gap:12px;flex-wrap:wrap">
          <span class="badge overall" :class="report.overall">
            {{ OVERALL_TEXT[report.overall] || report.overall }}
          </span>
          <span class="muted">
            生成时间 {{ report.generatedAt }}<span v-if="cache === 'hit'">（≤60s 缓存）</span>
            · schema v{{ report.schemaVersion }}
            · 检测对象 ComfyUI（{{ report.comfy?.base }}）
          </span>
        </div>
        <table class="count-table">
          <thead>
            <tr><th v-for="c in counts" :key="c.label">{{ c.label }}</th></tr>
          </thead>
          <tbody>
            <tr>
              <td v-for="c in counts" :key="c.label"
                  :class="{ 'bad-text': c.label !== '已装节点' && c.label !== '建议操作' && c.value > 0 }">
                {{ c.value }}
              </td>
            </tr>
          </tbody>
        </table>
      </div>

      <!-- 明细表 -->
      <div class="card">
        <h3>明细</h3>
        <table>
          <thead><tr><th style="width:30%">检查项</th><th style="width:12%">状态</th><th>详情</th></tr></thead>
          <tbody>
            <template v-for="(row, i) in detailRows" :key="i">
              <tr v-if="i === 0 || detailRows[i - 1].group !== row.group" class="group">
                <td colspan="3">{{ groupLabels[row.group] || row.group }}</td>
              </tr>
              <tr>
                <td>{{ row.item }}</td>
                <td><span class="badge" :class="row.status">{{ STATUS_TEXT[row.status] || row.status }}</span></td>
                <td>
                  {{ row.value }}
                  <div v-if="row.reason" class="muted" style="font-size:12px">{{ row.reason }}</div>
                </td>
              </tr>
            </template>
          </tbody>
        </table>
      </div>

      <!-- 缺失项清单（表格化） -->
      <div class="card">
        <h3>缺失项</h3>
        <table v-if="missingItems.length">
          <thead><tr><th style="width:10%">状态</th><th style="width:22%">类型</th>
                   <th style="width:30%">名称</th><th>原因</th></tr></thead>
          <tbody>
            <tr v-for="(m, i) in missingItems" :key="i">
              <td class="bad-text">缺失</td>
              <td>{{ m.kind }}</td>
              <td class="mono">{{ m.name }}</td>
              <td class="muted">{{ m.reason || '—' }}</td>
            </tr>
          </tbody>
        </table>
        <div v-else class="empty-ok">（无缺失项）</div>
      </div>

      <!-- 建议操作（仅文案，不出现任何安装/下载按钮） -->
      <div class="card">
        <h3>建议操作</h3>
        <div v-if="!report.actions?.length" class="muted">（无建议操作）</div>
        <table v-else>
          <thead><tr><th style="width:26%">操作</th><th style="width:26%">对象</th><th>说明</th></tr></thead>
          <tbody>
            <tr v-for="(a, i) in report.actions" :key="i">
              <td><span class="badge warning">{{ ACTION_TEXT[a.action] || a.action }}</span></td>
              <td>{{ a.target }}<template v-if="a.category">（{{ a.category }}）</template></td>
              <td class="muted">{{ a.detail }}</td>
            </tr>
          </tbody>
        </table>
        <div class="note-box muted">
          以上仅为检测建议文案；本页与后端均不会执行任何安装、下载或环境改动。
        </div>
      </div>
    </template>
  </div>
</template>
