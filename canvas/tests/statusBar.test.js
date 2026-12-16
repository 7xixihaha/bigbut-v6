// 底部状态条组件（UI v2）：运行状态文案 / 部分计费口径 / 最近错误 / 取消 emit。
import { describe, it, expect } from 'vitest'
import { mount } from '@vue/test-utils'
import StatusBar from '../src/components/StatusBar.vue'

const run = over => ({ id: '', status: '', mode: '', chargedTotal: 0,
                       partial: false, estimate: null, ...over })

describe('StatusBar', () => {
  it('空闲时不显示运行 id / 计费 / 取消按钮', () => {
    const w = mount(StatusBar, { props: { run: run() } })
    expect(w.text()).toContain('空闲')
    expect(w.find('.mono').exists()).toBe(false)
    expect(w.find('.sb-cancel').exists()).toBe(false)
  })

  it('运行中显示状态/运行 id/预估，并可 emit cancel', async () => {
    const w = mount(StatusBar, { props: { run: run({
      id: 'run_abcdef123456', status: 'running', mode: 'dry-run', estimate: 7 }) } })
    expect(w.text()).toContain('运行中')
    expect(w.text()).toContain('run_abcdef12…')
    expect(w.text()).toContain('预估 7 分')
    await w.find('.sb-cancel').trigger('click')
    expect(w.emitted('cancel')).toHaveLength(1)
  })

  it('完成态展示计费分值；failed 且有扣费时标注部分计费+dry-run 口径', () => {
    const ok = mount(StatusBar, { props: { run: run({
      id: 'run_x', status: 'succeeded', chargedTotal: 12 }) } })
    expect(ok.text()).toContain('已完成')
    expect(ok.text()).toContain('12 分')

    const part = mount(StatusBar, { props: { run: run({
      id: 'run_y', status: 'failed', mode: 'dry-run', chargedTotal: 3, partial: true }) } })
    expect(part.text()).toContain('已计费 3 分（部分，dry-run）')
  })

  it('最近错误展示并可截断（title 保留全文）', () => {
    const w = mount(StatusBar, { props: { run: run({ status: 'failed' }),
      lastError: '图像生成：上游文本端口缺失' } })
    expect(w.find('.sb-err').text()).toContain('图像生成：上游文本端口缺失')
    expect(w.find('.sb-err').attributes('title'))
      .toBe('图像生成：上游文本端口缺失')
  })

  it('右侧展示当前估价与余额（有值时）', () => {
    const w = mount(StatusBar, { props: { run: run(), estimate: 5, balance: 888 } })
    expect(w.text()).toContain('当前预估 5 分')
    expect(w.text()).toContain('余额 888')
  })
})
