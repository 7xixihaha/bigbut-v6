<script setup>
// 七步项目导入弹层（七步 → 画布单向桥接，SEVEN_CANVAS_BRIDGE §2；v2 增量）：
// 打开即 GET /seven-step/projects；左侧项目单选（current 默认选中）、右侧该集列表单选；
// 步骤 1–7 多选 chip（默认全选，圆点徽标色 = 就绪度 ready/incomplete/blocked/na）；
// 「同时导入旧产物文件」开关（include_assets，默认关）；
// 「只导入已有产物」开关（products_only，v2）：强制 steps=[6,7]+include_assets=true，
// 勾选后步骤 chips 与旧产物开关禁用（body 不带 steps/include_assets）。
// 「预览」只给摘要（优先读响应 stats（v2），无 stats 时回退前端计数；
// 另渲染 missing 缺失依赖列表），不渲染图本体；
// 「确认导入」emit('imported', res)，由 App 落图（applyServerGraph + 记忆 + ok toast）。
// 任何请求失败：emit('toast', bad)，弹层不关、保留已选项；401 提示「请先登录」。
// 入口预选（v2.1）：七步页「画布视图」按钮带 ?project_id=&episode_no= 时，App 解析后
// 经 initialProjectId/initialEpisodeNo 传入；命中则预选该项目/集，未命中回退默认
// （当前项目）——不自动导入，选择权仍在用户。
import { ref, computed, onMounted } from 'vue'
import { api } from '../lib/api'

const emit = defineEmits(['close', 'imported', 'toast'])

const props = defineProps({
  initialProjectId: { type: String, default: '' },
  initialEpisodeNo: { type: Number, default: null },
})

// 步骤就绪度 → 徽标配色（对齐全局 chip 语义：ok/warn/bad；na 灰）
const STATE_CLS = { ready: 'ok', incomplete: 'warn', blocked: 'bad', na: 'dim' }

const loading = ref(true)
const loadError = ref('')
const projects = ref([])
const selProjectId = ref('')
const selEpisodeNo = ref(null)
const selSteps = ref([])           // 选中的步骤号（1..7），默认全选
const includeAssets = ref(false)   // 同时导入旧产物文件（默认关：会复制文件落盘）
const productsOnly = ref(false)    // 只导入已有产物（v2）：跳过结构与提示词
const busy = ref(false)            // 预览/导入请求进行中
const preview = ref(null)          // 最近一次预览结果 {graph, warnings, skipped, stats?, missing?}

const curProject = computed(() =>
  projects.value.find(p => p.project_id === selProjectId.value) || null)
const curEpisode = computed(() =>
  curProject.value?.episodes?.find(e => e.no === selEpisodeNo.value) || null)
const stepChips = computed(() => curEpisode.value?.steps || [])
const canSubmit = computed(() =>
  !!curProject.value && !!curEpisode.value &&
  (productsOnly.value || selSteps.value.length > 0))

// 预览摘要：优先读响应 stats（v2 §2.3：nodes/edges/by_type 五类分列），
// 后端未返回 stats 时回退本地按图体计数（兼容 v1 形状响应）。
const previewSummary = computed(() => {
  const p = preview.value || {}
  const g = p.graph || {}
  const counts = { text: 0, image: 0, video: 0, audio: 0, asset: 0 }
  for (const n of g.nodes || []) if (n.type in counts) counts[n.type]++
  const stats = p.stats || null
  return {
    counts: stats?.by_type ? { ...counts, ...stats.by_type } : counts,
    total: stats ? stats.nodes : (g.nodes || []).length,
    edges: stats ? stats.edges : (g.edges || []).length,
  }
})

// 机器可读缺失依赖（v2 §2.3）：[{step, kind, ref?, reason}]；无则不渲染
const missingList = computed(() => preview.value?.missing || [])

onMounted(load)

async function load() {
  loading.value = true
  loadError.value = ''
  try {
    const res = await api.sevenProjects()
    projects.value = res.projects || []
    // 入口预选：initialProjectId 命中项目列表则预选它（含集号命中校验），否则回退当前项目
    const wanted = props.initialProjectId
      ? projects.value.find(p => p.project_id === props.initialProjectId) : null
    const d = wanted || projects.value.find(p => p.current) || projects.value[0]
    if (d) {
      selectProject(d.project_id)
      if (props.initialEpisodeNo != null &&
          curProject.value?.episodes?.some(e => e.no === props.initialEpisodeNo)) {
        selectEpisode(props.initialEpisodeNo)
      }
    }
  } catch (e) {
    loadError.value = e.message
    fail(e)
  } finally {
    loading.value = false
  }
}

function selectProject(pid) {
  selProjectId.value = pid
  selEpisodeNo.value =
    projects.value.find(p => p.project_id === pid)?.episodes?.[0]?.no ?? null
  resetPerEpisode()
}

function selectEpisode(no) {
  selEpisodeNo.value = no
  resetPerEpisode()
}

// 切项目/集后：步骤恢复默认全选；旧预览作废（选择已变，摘要不再成立）
function resetPerEpisode() {
  selSteps.value = stepChips.value.map(s => s.step)
  preview.value = null
}

function toggleStep(no) {
  if (productsOnly.value) return   // 勾选只导产物时 chips 禁用（双保险）
  preview.value = null
  selSteps.value = selSteps.value.includes(no)
    ? selSteps.value.filter(x => x !== no)
    : [...selSteps.value, no].sort((a, b) => a - b)
}

// 勾选「只导入已有产物」：include_assets 被服务端强制为 true，界面同步勾上并禁用
function onProductsOnly() {
  if (productsOnly.value) includeAssets.value = true
  preview.value = null
}

function buildBody(pv) {
  if (productsOnly.value) {
    // v2 §2.2：products_only 模式 body 不带 steps/include_assets（服务端强制 [6,7]/true）
    return { project_id: selProjectId.value, episode_no: selEpisodeNo.value,
             products_only: true, preview: pv }
  }
  return { project_id: selProjectId.value, episode_no: selEpisodeNo.value,
           steps: [...selSteps.value], include_assets: includeAssets.value,
           preview: pv }
}

async function doPreview() {
  if (!canSubmit.value || busy.value) return
  busy.value = true
  try { preview.value = await api.importSevenStep(buildBody(true)) }
  catch (e) { fail(e) }
  finally { busy.value = false }
}

async function doImport() {
  if (!canSubmit.value || busy.value) return
  busy.value = true
  try { emit('imported', await api.importSevenStep(buildBody(false))) }
  catch (e) { fail(e) }
  finally { busy.value = false }
}

function fail(e) {
  emit('toast', { type: 'bad', text: e.status === 401 ? '请先登录' : e.message })
}
</script>

<template>
  <div class="modal-mask" @click.self="emit('close')">
    <div class="modal si-modal">
      <h3>导入七步项目</h3>
      <p class="si-sub">把「矩阵逻辑工作流（七步）」某集的已完成产出导入为画布快照（单向、不回写）。</p>

      <div v-if="loading" class="empty">加载中…</div>
      <div v-else-if="loadError" class="empty">加载失败：{{ loadError }}</div>
      <div v-else-if="!projects.length" class="empty">未找到七步项目数据</div>

      <template v-else>
        <div class="si-cols">
          <div class="si-col">
            <div class="si-col-title">项目</div>
            <button v-for="p in projects" :key="p.project_id" class="si-row si-project"
                    :class="{ on: p.project_id === selProjectId }"
                    @click="selectProject(p.project_id)">
              <span class="si-row-t">{{ p.name }}</span>
              <span v-if="p.current" class="chip ok si-cur">当前</span>
            </button>
          </div>
          <div class="si-col">
            <div class="si-col-title">集</div>
            <template v-if="curProject?.episodes?.length">
              <button v-for="e in curProject.episodes" :key="e.no" class="si-row si-episode"
                      :class="{ on: e.no === selEpisodeNo }" @click="selectEpisode(e.no)">
                <span class="si-row-t">第{{ e.no }}集 · {{ e.title }}</span>
              </button>
            </template>
            <div v-else class="empty">该项目暂无集数据</div>
          </div>
        </div>

        <template v-if="curEpisode">
          <div class="si-col-title">步骤（默认全选，可只导部分）</div>
          <div class="si-steps">
            <button v-for="s in stepChips" :key="s.step" class="si-step"
                    :class="{ on: selSteps.includes(s.step) }"
                    :disabled="productsOnly"
                    :title="s.name + '：' + (s.label || s.state)"
                    @click="toggleStep(s.step)">
              <i class="si-dot" :class="STATE_CLS[s.state] || 'dim'"></i>
              {{ s.step }}·{{ s.name }}
            </button>
          </div>

          <label class="si-assets">
            <input type="checkbox" v-model="includeAssets" :disabled="productsOnly"
                   @change="preview = null" />
            同时导入旧产物文件
            <span class="si-hint">勾选后会把⑥⑦步的旧视频等文件复制进画布资产库（体积可能较大；默认只导入结构与提示词）</span>
          </label>
          <label class="si-products">
            <input type="checkbox" v-model="productsOnly" @change="onProductsOnly" />
            只导入已有产物
            <span class="si-hint">跳过结构与提示词，仅把⑥⑦旧产物文件复制进画布资产库</span>
          </label>
        </template>

        <div v-if="preview" class="si-summary">
          <div class="si-col-title">预览摘要（不落盘）</div>
          <div class="si-counts">
            <span>文本 {{ previewSummary.counts.text }}</span>
            <span>图像 {{ previewSummary.counts.image }}</span>
            <span>视频 {{ previewSummary.counts.video }}</span>
            <span>音频 {{ previewSummary.counts.audio }}</span>
            <span>资产 {{ previewSummary.counts.asset }}</span>
            <span class="si-edges">边 {{ previewSummary.edges }}</span>
          </div>
          <div v-if="preview.warnings?.length" class="si-list">
            <div class="si-col-title">警告</div>
            <ul><li v-for="(w, i) in preview.warnings" :key="'w' + i">{{ w }}</li></ul>
          </div>
          <div v-if="preview.skipped?.length" class="si-list">
            <div class="si-col-title">跳过</div>
            <ul>
              <li v-for="(s, i) in preview.skipped" :key="'s' + i">步骤{{ s.step }}：{{ s.reason }}</li>
            </ul>
          </div>
          <div v-if="missingList.length" class="si-list si-missing">
            <div class="si-col-title">缺失依赖</div>
            <ul>
              <li v-for="(m, i) in missingList" :key="'m' + i">[{{ m.step }}·{{ m.kind }}] {{ m.reason }}</li>
            </ul>
          </div>
        </div>

        <div class="si-actions">
          <button class="si-preview-btn" :disabled="!canSubmit || busy" @click="doPreview">预览</button>
          <button class="primary si-import-btn" :disabled="!canSubmit || busy"
                  @click="doImport">确认导入</button>
        </div>
      </template>
    </div>
  </div>
</template>

<style scoped>
/* 复用全局 .modal-mask/.modal 遮罩与卡片；仅加宽以容纳双列选择器 */
.modal.si-modal { width: 720px; max-width: 92vw; }
.si-sub { margin: -6px 0 10px; font-size: 11px; color: var(--ink-dim); }
.si-cols { display: flex; gap: 10px; margin-bottom: 10px; }
.si-col { flex: 1; min-width: 0; max-height: 180px; overflow: auto; }
.si-col-title { font-size: 12px; color: var(--ink-dim); margin-bottom: 6px; }
.si-row {
  display: flex; align-items: center; gap: 6px; width: 100%;
  text-align: left; margin-bottom: 6px; padding: 6px 9px;
}
.si-row.on { border-color: var(--accent); background: rgba(79, 140, 255, 0.12); }
.si-row .si-row-t {
  flex: 1; min-width: 0;
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
.si-cur { flex: none; padding: 0 7px; font-size: 11px; }
.si-steps { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 10px; }
.si-step {
  display: inline-flex; align-items: center; gap: 5px;
  padding: 3px 9px; border-radius: 999px; font-size: 12px;
}
.si-step.on { border-color: var(--accent); color: var(--ink); background: rgba(79, 140, 255, 0.12); }
.si-step:disabled { opacity: 0.45; cursor: not-allowed; }
.si-dot { width: 8px; height: 8px; border-radius: 50%; background: #55606c; flex: none; }
.si-dot.ok { background: var(--ok); }
.si-dot.warn { background: var(--warn); }
.si-dot.bad { background: var(--bad); }
.si-assets, .si-products { display: flex; align-items: center; gap: 6px; font-size: 12px; margin-bottom: 10px; }
.si-assets input, .si-products input { width: auto; }
.si-assets input:disabled, .si-products input:disabled { cursor: not-allowed; }
.si-hint { color: var(--ink-dim); font-size: 11px; }
.si-summary {
  border: 1px dashed var(--line); border-radius: 8px;
  padding: 10px; margin-bottom: 10px;
}
.si-counts { display: flex; flex-wrap: wrap; gap: 10px; font-size: 12px; margin-bottom: 6px; }
.si-edges { color: var(--ink-dim); }
.si-list ul { margin: 0; padding-left: 18px; font-size: 12px; color: var(--ink-dim); }
.si-actions { display: flex; justify-content: flex-end; gap: 8px; }
</style>
