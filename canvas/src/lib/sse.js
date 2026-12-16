// 运行事件流：SSE（event/data/id 三行）。EventSource 自带 Last-Event-ID 断线续播；
// 终态事件到达后由调用方关闭。
const TERMINAL = new Set(['run.succeeded', 'run.failed', 'run.cancelled'])
export function openRunStream(runId, { onEvent, onError }) {
  const es = new EventSource('/api/canvas/runs/' + encodeURIComponent(runId) + '/events')
  es.onerror = () => { if (onError) onError() }
  es.onmessage = () => { /* 兜底：未命名事件忽略 */ }
  const NAMES = ['run.started', 'node.started', 'node.progress', 'node.succeeded',
    'node.failed', 'node.cancelled', 'run.succeeded', 'run.failed', 'run.cancelled']
  for (const name of NAMES) {
    es.addEventListener(name, ev => {
      let data = {}
      try { data = JSON.parse(ev.data) } catch { /* 忽略坏帧 */ }
      onEvent(name, data)
      // 注意：run.started 也以 "run." 开头，不能用它判断终态（曾致流在首帧即被关闭）。
      if (TERMINAL.has(name)) es.close()
    })
  }
  return es
}
