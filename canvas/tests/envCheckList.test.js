// 环境体检列表化布局（feat/v6b-env-list）回归钉：
// 1) 抽屉顶部仅一行摘要（总状态 / 示例基线 N/M / 示例基线标签 / 操作按钮）；
// 2) 基线固定列表格：示例基线 | 结果 | 缺节点 | 缺模型 | 操作（A16 文案）；
// 3) 筛选（全部/基线可运行/基线有缺失）+ 基线名搜索 + 行点击展开详情；
// 4) 完整报告页概览计数表格化 + 缺失项表格化（保留导出）。
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import EnvCheckCard from '../src/components/EnvCheckCard.vue'

// 与 lib/envReport.fetchEnvSummary 返回形状一致的合成摘要（readiness/missing 预计算）。
const SUMMARY = {
  state: 'ok',
  worst: 'missing',
  runnable: 1,
  total: 5,
  synthetic: 'desktop_env/fixtures/01_all_ok.json',
  items: [
    { fixture: 'all_ok', label: '示例基线·全部正常',
      report: { comfy: { reachable: true, systemStats: { system: { comfyui_version: '0.3.10' } } },
                gpu: { status: 'ok', devices: ['NVIDIA RTX 4090'] }, nodes: { missing: [] }, models: {} },
      readiness: { cls: 'ok', text: '可运行' }, missing: { nodes: 0, models: 0 } },
    { fixture: 'missing_node', label: '示例基线·缺失节点',
      report: { comfy: { reachable: true }, nodes: { missing: [ { classType: 'KSampler' },
                { classType: 'VAELoader' } ] }, models: {} },
      readiness: { cls: 'bad', text: '缺节点' }, missing: { nodes: 2, models: 0 } },
    { fixture: 'missing_model', label: '示例基线·缺失模型',
      report: { comfy: { reachable: true }, nodes: { missing: [] },
                models: { checkpoints: { 'sdxl.safetensors': { status: 'missing' } } } },
      readiness: { cls: 'bad', text: '缺模型' }, missing: { nodes: 0, models: 1 } },
    { fixture: 'api_unreachable', label: '示例基线·ComfyUI 不可达',
      report: { comfy: { reachable: false, reason: '连接被拒绝' }, nodes: { missing: [] }, models: {} },
      readiness: { cls: 'bad', text: '受阻' }, missing: { nodes: 0, models: 0 } },
    { fixture: 'unknown_dynamic', label: '示例基线·动态节点无法判断',
      report: { comfy: { reachable: true }, nodes: { missing: [], unknown: [ { classType: 'Custom' } ] },
                models: {} },
      readiness: { cls: 'warn', text: '无法判断' }, missing: { nodes: 0, models: 0 } },
  ],
}

vi.mock('../src/lib/envReport', async (importOriginal) => {
  const mod = await importOriginal()
  return { ...mod, fetchEnvSummary: vi.fn(async () => SUMMARY) }
})

const mountCard = async () => {
  const w = mount(EnvCheckCard)
  await flushPromises()
  return w
}

beforeEach(() => {
  vi.spyOn(window, 'open').mockImplementation(() => null)
})

describe('EnvCheckCard 列表化布局', () => {
  it('顶部仅一行摘要：总状态 / 示例基线 N/M / 示例基线标签', async () => {
    const w = await mountCard()
    const head = w.find('.ehead')
    expect(head.exists()).toBe(true)
    expect(head.text()).toContain('总状态：存在缺失')
    expect(head.text()).toContain('示例基线 1/5')
    expect(head.text()).toContain('示例基线（合成）')
    // 摘要行只有三个按钮：重新体检 / 完整报告 / 收起
    expect(head.findAll('button').map(b => b.text())).toEqual(
      ['↻ 重新体检', '完整报告', '收起 ▴'])
  })

  it('基线为固定列表格，表头与行数正确', async () => {
    const w = await mountCard()
    expect(w.find('th:nth-child(1)').text()).toBe('示例基线')
    expect(w.find('th:nth-child(2)').text()).toBe('结果')
    expect(w.find('th:nth-child(3)').text()).toBe('缺节点')
    expect(w.find('th:nth-child(4)').text()).toBe('缺模型')
    expect(w.find('th:nth-child(5)').text()).toBe('操作')
    expect(w.findAll('tr.scene-row')).toHaveLength(5)
  })

  it('筛选：全部 / 可运行 / 有缺失', async () => {
    const w = await mountCard()
    const btns = () => w.findAll('.seg button')
    await btns()[1].trigger('click')            // 可运行
    expect(w.findAll('tr.scene-row')).toHaveLength(1)
    await btns()[2].trigger('click')            // 有缺失
    expect(w.findAll('tr.scene-row')).toHaveLength(4)
    await btns()[0].trigger('click')            // 全部
    expect(w.findAll('tr.scene-row')).toHaveLength(5)
  })

  it('搜索基线名（含 fixture key）', async () => {
    const w = await mountCard()
    await w.find('input.search').setValue('模型')
    expect(w.findAll('tr.scene-row')).toHaveLength(1)
    expect(w.find('tr.scene-row .name').text()).toBe('示例基线·缺失模型')
    await w.find('input.search').setValue('api_unreachable')
    expect(w.findAll('tr.scene-row')).toHaveLength(1)
    await w.find('input.search').setValue('不存在')
    expect(w.find('td.empty-row').exists()).toBe(true)
  })

  it('行点击展开详情，再次点击收起；操作列直达完整报告', async () => {
    const w = await mountCard()
    expect(w.findAll('tr.detail-row')).toHaveLength(0)
    await w.findAll('tr.scene-row')[1].trigger('click')   // 示例基线·缺失节点
    expect(w.findAll('tr.detail-row')).toHaveLength(1)
    const d = w.find('tr.detail-row').text()
    expect(d).toContain('KSampler')
    expect(d).toContain('VAELoader')
    await w.findAll('tr.scene-row')[1].trigger('click')
    expect(w.findAll('tr.detail-row')).toHaveLength(0)
    // 操作列按钮带 ?fixture= 直达，且不触发行展开
    await w.findAll('tr.scene-row')[2].find('button.link').trigger('click')
    expect(window.open).toHaveBeenCalledWith('/env-report.html?fixture=missing_model',
      '_blank', 'noopener')
    expect(w.findAll('tr.detail-row')).toHaveLength(0)
  })

  it('未启用状态：单行列表化提示', async () => {
    const { fetchEnvSummary } = await import('../src/lib/envReport')
    fetchEnvSummary.mockResolvedValueOnce({ state: 'notEnabled' })
    const w = mount(EnvCheckCard)
    await flushPromises()
    expect(w.find('.envcard.slim').exists()).toBe(true)
    expect(w.text()).toContain('未启用')
  })
})

describe('env-report 完整报告页表格化', () => {
  const REPORT = {
    overall: 'missing', generatedAt: '2026-01-01T00:00:00Z', schemaVersion: 1,
    comfy: { base: 'http://127.0.0.1:8188', reachable: true, status: 'ok',
             systemStats: { system: { comfyui_version: '0.3.10' } }, objectInfoNodeCount: 42 },
    base: { os: { system: 'Windows', release: '10', machine: 'AMD64', platform: 'Windows' },
            python: { version: '3.11.8' }, cpu: { logicalCores: 16 },
            memory: { totalGB: 32 }, disk: { currentDriveFreeGB: 120 } },
    gpu: { status: 'ok', devices: ['NVIDIA RTX 4090'] },
    nodes: { installed: ['LoadImage'], missing: [ { classType: 'KSampler', reason: '未安装' } ],
             unknown: [] },
    models: { checkpoints: { 'sdxl.safetensors': { status: 'missing', reason: '文件不存在' } } },
    actions: [ { action: 'install-node', target: 'KSampler', detail: '安装节点包' } ],
  }

  const mountPage = async () => {
    const { default: EnvReport } = await import('../src-env/EnvReport.vue')
    vi.stubGlobal('fetch', vi.fn(async () => ({
      status: 200, ok: true, json: async () => REPORT })))
    const w = mount(EnvReport)
    await flushPromises()
    return w
  }

  it('概览计数为固定指标列表格，缺失项为状态/类型/名称/原因表格', async () => {
    const w = await mountPage()
    expect(w.findAll('.count-table th').map(t => t.text())).toEqual(
      ['已装节点', '缺失节点', '无法判断节点', '缺失模型/素材', '建议操作'])
    const missCard = w.findAll('.card').find(c => c.find('h3').text() === '缺失项')
    const missTable = missCard.find('table')
    expect(missTable.find('thead').text()).toContain('类型')
    expect(missTable.find('thead').text()).toContain('原因')
    expect(missTable.text()).toContain('KSampler')
    expect(missTable.text()).toContain('sdxl.safetensors')
    expect(missTable.text()).toContain('文件不存在')
  })

  it('保留场景下拉与导出 JSON（客户端下载，不发新请求）', async () => {
    const w = await mountPage()
    expect(w.find('select').exists()).toBe(true)
    expect(w.text()).toContain('导出 JSON')
    expect(w.text()).toContain('示例基线（合成 fixtures）')
  })
})
