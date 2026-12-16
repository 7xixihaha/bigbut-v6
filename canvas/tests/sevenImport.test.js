// 七步 → 画布单向桥接：App 顶栏入口 + SevenImportModal 弹层（七步项目选择/预览/确认）。
// 覆盖：projects 空态 / 项目·集·步骤 chip 渲染与默认选中 / 预览摘要（计数+warnings+skipped）/
// 预览失败 400 → bad toast 且弹层保留、已选项不变 / 401 提示 / 确认导入成功 →
// applyServerGraph 落图 + rememberLastGraph + ok toast（经 App 集成断言，含顶栏入口）。
// v2 增量：products_only 开关联动（chips/include_assets 禁用 + body 分支）、
// 预览摘要优先读 stats（回退本地计数）、missing 缺失依赖列表渲染/隐藏。
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { REGISTRY_FIXTURE } from './fixtures.js'
import { parseSevenCtx } from '../src/lib/entryCtx'

const h = vi.hoisted(() => ({
  projects: [],
  projectsErr: null,
  importRes: null,
  importErr: null,
  importBodies: [],
}))

vi.mock('../src/lib/api', () => ({
  api: {
    nodeTypes: vi.fn(async () => REGISTRY_FIXTURE),
    sevenProjects: vi.fn(async () => {
      if (h.projectsErr) throw h.projectsErr
      return { ok: true, projects: h.projects }
    }),
    importSevenStep: vi.fn(async body => {
      h.importBodies.push(body)
      if (h.importErr) throw h.importErr
      return h.importRes
    }),
    listGraphs: vi.fn(async () => ({ graphs: [] })),
    getGraph: vi.fn(async () => {
      throw Object.assign(new Error('HTTP 404'), { status: 404 })
    }),
    createGraph: vi.fn(async () => ({ graph: { id: 'graph_t', version: 1 } })),
    saveGraph: vi.fn(async () => ({ graph: { version: 2 } })),
    runGraph: vi.fn(async () => ({ run_id: 'run_t', billing_mode: 'dry-run', estimate: 0 })),
    getRun: vi.fn(async () => ({})),
    cancelRun: vi.fn(async () => ({})),
    estimatePost: vi.fn(async () => ({ estimate: 0 })),
    deleteGraph: vi.fn(async () => ({})),
  },
}))

vi.mock('../src/lib/sse', () => ({
  openRunStream: vi.fn(() => ({ close() {} })),
}))

vi.mock('@vue-flow/core', async () => {
  const { h: hh, ref } = await import('vue')
  const selN = ref([]); const selE = ref([])
  return {
    VueFlow: { name: 'VueFlow', inheritAttrs: false,
               setup(_, { slots }) { return () => hh('div', { class: 'vue-flow' }, slots.default?.()) } },
    Handle: { name: 'Handle', inheritAttrs: false, setup() { return () => null } },
    Position: { Left: 'left', Right: 'right', Top: 'top', Bottom: 'bottom' },
    useVueFlow: () => ({ onConnect: vi.fn(), onMoveEnd: vi.fn(), fitView: vi.fn(),
      getSelectedNodes: selN, getSelectedEdges: selE,
      removeNodes: vi.fn(), removeEdges: vi.fn() }),
  }
})
vi.mock('@vue-flow/background', async () => {
  const { h: hh } = await import('vue')
  return { Background: { setup() { return () => hh('div') } } }
})
vi.mock('@vue-flow/controls', async () => {
  const { h: hh } = await import('vue')
  return { Controls: { setup() { return () => hh('div') } } }
})
vi.mock('@vue-flow/minimap', async () => {
  const { h: hh } = await import('vue')
  return { MiniMap: { setup() { return () => hh('div') } } }
})
vi.mock('../src/components/EnvCheckCard.vue', async () => {
  const { h: hh } = await import('vue')
  return { default: { setup() { return () => hh('div', { class: 'env-card-stub' }) } } }
})

import App from '../src/App.vue'

// ---------------- 夹具：七步 projects / 预览与导入响应 ----------------
const STEP_NAMES = ['输入统一', '故事开发', '剧本定稿', '资产合同', '分镜分段', '开拍', '成片审查']
const stepsWith = readyCount => STEP_NAMES.map((name, i) => ({
  step: i + 1, name, label: i < readyCount ? '查看' : '继续',
  state: i < readyCount ? 'ready' : 'incomplete',
}))

const PROJECTS = [
  { project_id: 'p_old', name: '旧项目', current: false,
    episodes: [{ no: 1, title: '旧一集', status: 'script_ready', steps: stepsWith(7) }] },
  { project_id: 'p_cur', name: '当前项目', current: true,
    episodes: [
      { no: 1, title: '第一集', status: 'script_ready', steps: stepsWith(7) },
      { no: 2, title: '第二集', status: 'draft', steps: stepsWith(3) },
    ] },
]

const IMPORT_GRAPH = {
  id: 'graph_imp1', version: 1, title: '七步快照·第一集', viewport: { x: 0, y: 0, zoom: 1 },
  nodes: [
    { id: 'n1', type: 'text', position: { x: 0, y: 0 }, data: { title: '①输入统一', params: { prompt: 'x' } } },
    { id: 'n2', type: 'text', position: { x: 0, y: 0 }, data: { title: '②故事开发', params: {} } },
    { id: 'n3', type: 'image', position: { x: 0, y: 0 }, data: { title: '④资产·主角', params: {} } },
    { id: 'n4', type: 'video', position: { x: 0, y: 0 }, data: { title: '⑤分镜s1', params: {} } },
    { id: 'n5', type: 'audio', position: { x: 0, y: 0 }, data: { title: '⑤配音s1', params: {} } },
  ],
  edges: [
    { id: 'e1', source: 'n1', source_port: 'out', target: 'n2', target_port: 'prompt' },
  ],
}
const PREVIEW_RES = { ok: true, preview: true, graph: IMPORT_GRAPH,
  warnings: ['分镜s1 为 I2V，重跑前需手动连接首帧'],
  skipped: [{ step: 6, reason: '未勾选旧产物文件' }] }
const IMPORT_RES = { ok: true, graph: IMPORT_GRAPH,
  warnings: [], skipped: [{ step: 6, reason: '未勾选旧产物文件' }] }

const openModal = async () => {
  const w = mount(App)
  await flushPromises()   // loadRegistry + restoreLastGraph
  const btn = w.findAll('button').find(b => b.text().includes('导入七步项目'))
  expect(btn).toBeTruthy()
  await btn.trigger('click')
  await flushPromises()   // 弹层挂载 → GET seven-step/projects
  return w
}

beforeEach(() => {
  localStorage.clear()
  h.projects = []; h.projectsErr = null
  h.importRes = null; h.importErr = null; h.importBodies = []
})

describe('七步导入入口（单向桥接 v1）', () => {
  it('projects 为空数组时显示空态文案（不是错误）', async () => {
    const w = await openModal()
    expect(w.find('.si-modal').exists()).toBe(true)
    expect(w.text()).toContain('未找到七步项目数据')
    expect(w.find('.si-preview-btn').exists()).toBe(false)
  })

  it('正常数据：current 项目默认选中，第一集默认选中，7 个步骤 chip 默认全选', async () => {
    h.projects = PROJECTS
    const w = await openModal()
    const projs = w.findAll('.si-project')
    expect(projs).toHaveLength(2)
    expect(projs[0].classes()).not.toContain('on')
    expect(projs[1].classes()).toContain('on')            // current 的默认选中
    expect(projs[1].text()).toContain('当前项目')
    const eps = w.findAll('.si-episode')
    expect(eps).toHaveLength(2)
    expect(eps[0].classes()).toContain('on')              // 第一集默认
    expect(eps[0].text()).toContain('第一集')
    const chips = w.findAll('.si-step')
    expect(chips).toHaveLength(7)
    expect(chips.every(c => c.classes().includes('on'))).toBe(true)   // 默认全选
    expect(chips[0].text()).toContain('输入统一')
    // 就绪度徽标色：第一集 7 步全 ready → ok
    expect(chips[0].find('.si-dot').classes()).toContain('ok')
    expect(chips[6].find('.si-dot').classes()).toContain('ok')
    // 切到第二集：步骤恢复默认全选、徽标色跟随该集
    await eps[1].trigger('click')
    const chips2 = w.findAll('.si-step')
    expect(chips2.every(c => c.classes().includes('on'))).toBe(true)
    expect(chips2[2].find('.si-dot').classes()).toContain('ok')
    expect(chips2[3].find('.si-dot').classes()).toContain('warn')
  })

  it('预览成功：摘要区出现五类节点计数、边数、warnings 与 skipped；请求体携带选择', async () => {
    h.projects = PROJECTS
    h.importRes = PREVIEW_RES
    const w = await openModal()
    await w.findAll('.si-step')[6].trigger('click')   // 取消第 7 步
    await w.find('.si-assets input').setValue(true)   // include_assets 开
    await w.find('.si-preview-btn').trigger('click')
    await flushPromises()
    expect(h.importBodies[0]).toEqual({ project_id: 'p_cur', episode_no: 1,
      steps: [1, 2, 3, 4, 5, 6], include_assets: true, preview: true })
    const sum = w.find('.si-summary')
    expect(sum.exists()).toBe(true)
    expect(sum.text()).toContain('文本 2')
    expect(sum.text()).toContain('图像 1')
    expect(sum.text()).toContain('视频 1')
    expect(sum.text()).toContain('音频 1')
    expect(sum.text()).toContain('资产 0')
    expect(sum.text()).toContain('边 1')
    expect(sum.text()).toContain('分镜s1 为 I2V，重跑前需手动连接首帧')
    expect(sum.text()).toContain('步骤6：未勾选旧产物文件')
    expect(w.find('.si-modal').exists()).toBe(true)   // 预览不关弹层
  })

  it('预览失败 400：bad toast 提示中文原因，弹层保留且已选项不变', async () => {
    h.projects = PROJECTS
    h.importErr = Object.assign(
      new Error('该项目第 1 集暂无已完成的七步产出，无法生成画布快照'),
      { status: 400, error_code: 'invalid_request' })
    const w = await openModal()
    await w.find('.si-preview-btn').trigger('click')
    await flushPromises()
    expect(w.find('.toast.bad').text()).toContain('暂无已完成的七步产出')
    expect(w.find('.si-modal').exists()).toBe(true)
    expect(w.findAll('.si-step.on')).toHaveLength(7)   // 已选项保留
    expect(w.find('.si-summary').exists()).toBe(false)
  })

  it('确认导入 401：提示「请先登录」，弹层不关', async () => {
    h.projects = PROJECTS
    h.importErr = Object.assign(new Error('未登录'),
      { status: 401, error_code: 'unauthorized' })
    const w = await openModal()
    await w.find('.si-import-btn').trigger('click')
    await flushPromises()
    expect(w.find('.toast.bad').text()).toBe('请先登录')
    expect(w.find('.si-modal').exists()).toBe(true)
  })

  it('确认导入成功：请求体 preview=false 且默认全步骤；关闭弹层、落图、记忆 lastGraph、ok toast 计数', async () => {
    h.projects = PROJECTS
    h.importRes = IMPORT_RES
    const w = await openModal()
    await w.find('.si-import-btn').trigger('click')
    await flushPromises()
    expect(h.importBodies[0]).toMatchObject({ project_id: 'p_cur', episode_no: 1,
      include_assets: false, preview: false })
    expect(h.importBodies[0].steps).toEqual([1, 2, 3, 4, 5, 6, 7])
    expect(w.find('.si-modal').exists()).toBe(false)            // 弹层关闭
    expect(window.__v6b.vfNodes.value).toHaveLength(5)          // applyServerGraph 落图
    expect(window.__v6b.vfNodes.value[2].data.g.type).toBe('image')
    expect(window.__v6b.graphMeta.id).toBe('graph_imp1')
    expect(localStorage.getItem('v6b:lastGraph')).toBe('graph_imp1')  // rememberLastGraph
    const ok = w.find('.toast.ok')
    expect(ok.exists()).toBe(true)
    expect(ok.text()).toContain('已导入七步快照（5 节点 / 1 边）')
  })
})

describe('七步导入 v2：只导入已有产物 + stats/missing', () => {
  it('勾选「只导入已有产物」：步骤 chips 禁用、旧产物开关强制勾选并禁用，body 不带 steps/include_assets', async () => {
    h.projects = PROJECTS
    h.importRes = PREVIEW_RES
    const w = await openModal()
    await w.find('.si-products input').setValue(true)
    const chips = w.findAll('.si-step')
    expect(chips).toHaveLength(7)
    expect(chips.every(c => c.attributes('disabled') !== undefined)).toBe(true)
    const assetsInput = w.find('.si-assets input')
    expect(assetsInput.attributes('disabled')).not.toBeUndefined()
    expect(assetsInput.element.checked).toBe(true)   // include_assets 强制 true
    await w.find('.si-preview-btn').trigger('click')
    await flushPromises()
    expect(h.importBodies[0]).toEqual({ project_id: 'p_cur', episode_no: 1,
      products_only: true, preview: true })
    // 取消勾选恢复可交互
    await w.find('.si-products input').setValue(false)
    expect(w.findAll('.si-step').every(c => c.attributes('disabled') === undefined)).toBe(true)
  })

  it('只导产物模式确认导入：body 为 {products_only:true, preview:false}', async () => {
    h.projects = PROJECTS
    h.importRes = IMPORT_RES
    const w = await openModal()
    await w.find('.si-products input').setValue(true)
    await w.find('.si-import-btn').trigger('click')
    await flushPromises()
    expect(h.importBodies[0]).toEqual({ project_id: 'p_cur', episode_no: 1,
      products_only: true, preview: false })
    expect(w.find('.si-modal').exists()).toBe(false)
  })

  it('预览摘要优先读 stats（v2）；无 stats 时回退前端计数', async () => {
    h.projects = PROJECTS
    h.importRes = { ok: true, preview: true, graph: IMPORT_GRAPH,
      warnings: [], skipped: [],
      stats: { nodes: 27, edges: 9,
               by_type: { text: 5, image: 4, video: 3, audio: 3, asset: 12 } } }
    const w = await openModal()
    await w.find('.si-preview-btn').trigger('click')
    await flushPromises()
    const sum = w.find('.si-summary')
    expect(sum.text()).toContain('文本 5')
    expect(sum.text()).toContain('图像 4')
    expect(sum.text()).toContain('视频 3')
    expect(sum.text()).toContain('音频 3')
    expect(sum.text()).toContain('资产 12')
    expect(sum.text()).toContain('边 9')
    // 回退路径：响应无 stats → 按图体计数（2 文本/1 图像/1 视频/1 音频/0 资产/1 边）
    h.importRes = PREVIEW_RES
    await w.find('.si-preview-btn').trigger('click')
    await flushPromises()
    const sum2 = w.find('.si-summary')
    expect(sum2.text()).toContain('文本 2')
    expect(sum2.text()).toContain('资产 0')
    expect(sum2.text()).toContain('边 1')
  })

  it('缺失依赖列表：有 missing 渲染 [step·kind] reason，无 missing 不显示', async () => {
    h.projects = PROJECTS
    h.importRes = { ok: true, preview: true, graph: IMPORT_GRAPH,
      warnings: [], skipped: [],
      missing: [{ step: 5, kind: 'first_frame', ref: '03',
                  reason: '分镜03 为 I2V，未找到可连线的首帧来源' }] }
    const w = await openModal()
    expect(w.find('.si-missing').exists()).toBe(false)   // 预览前不显示
    await w.find('.si-preview-btn').trigger('click')
    await flushPromises()
    const miss = w.find('.si-missing')
    expect(miss.exists()).toBe(true)
    expect(miss.text()).toContain('缺失依赖')
    expect(miss.text()).toContain('[5·first_frame]')
    expect(miss.text()).toContain('分镜03 为 I2V，未找到可连线的首帧来源')
    // 无 missing 的响应 → 不渲染该块
    h.importRes = PREVIEW_RES
    await w.find('.si-preview-btn').trigger('click')
    await flushPromises()
    expect(w.find('.si-missing').exists()).toBe(false)
  })
})

describe('七步页入口：parseSevenCtx 纯函数', () => {
  it('完整 query → {projectId, episodeNo}；仅 project_id → episodeNo=null', () => {
    expect(parseSevenCtx('?project_id=p_x&episode_no=3'))
      .toEqual({ projectId: 'p_x', episodeNo: 3 })
    expect(parseSevenCtx('?project_id=p_x'))
      .toEqual({ projectId: 'p_x', episodeNo: null })
    expect(parseSevenCtx('?project_id=p_x&episode_no=0'))
      .toEqual({ projectId: 'p_x', episodeNo: null })
  })
  it('缺 project_id / 非法集号 / 空 query / 畸形输入 → null 或集号 null', () => {
    expect(parseSevenCtx('?episode_no=2')).toBeNull()
    expect(parseSevenCtx('?project_id=&episode_no=2')).toBeNull()
    expect(parseSevenCtx('?project_id=p_x&episode_no=abc'))
      .toEqual({ projectId: 'p_x', episodeNo: null })
    expect(parseSevenCtx('?project_id=p_x&episode_no=-1'))
      .toEqual({ projectId: 'p_x', episodeNo: null })
    expect(parseSevenCtx('')).toBeNull()
    expect(parseSevenCtx('???')).toBeNull()
  })
  it('超长 project_id 截断到 64 字符（与后端白名单一致）', () => {
    const long = 'p'.repeat(80)
    expect(parseSevenCtx('?project_id=' + long).projectId).toHaveLength(64)
  })
})

describe('七步页入口：App 级 query 预选（画布视图按钮链路）', () => {
  const openModalWithQuery = async search => {
    window.history.replaceState(null, '', '/' + search)
    const w = await openModal()
    window.history.replaceState(null, '', '/')   // 还原，避免影响后续用例
    return w
  }

  it('?project_id=p_cur&episode_no=2 → 预选 p_cur 的第二集', async () => {
    h.projects = PROJECTS
    const w = await openModalWithQuery('?project_id=p_cur&episode_no=2')
    const projs = w.findAll('.si-project')
    expect(projs[0].classes()).not.toContain('on')
    expect(projs[1].classes()).toContain('on')            // p_cur 命中预选
    const eps = w.findAll('.si-episode')
    expect(eps[1].classes()).toContain('on')              // 第二集命中预选
    expect(eps[1].text()).toContain('第二集')
  })

  it('?project_id=p_old&episode_no=2 → 预选 p_old，集号未命中回退第一集', async () => {
    h.projects = PROJECTS
    const w = await openModalWithQuery('?project_id=p_old&episode_no=2')
    expect(w.findAll('.si-project')[0].classes()).toContain('on')
    const eps = w.findAll('.si-episode')
    expect(eps).toHaveLength(1)                           // p_old 只有第 1 集
    expect(eps[0].classes()).toContain('on')
  })

  it('?project_id=未知 → 回退默认（current 项目）', async () => {
    h.projects = PROJECTS
    const w = await openModalWithQuery('?project_id=nope')
    const projs = w.findAll('.si-project')
    expect(projs[1].classes()).toContain('on')            // current 兜底
    expect(projs[1].text()).toContain('当前项目')
  })
})
