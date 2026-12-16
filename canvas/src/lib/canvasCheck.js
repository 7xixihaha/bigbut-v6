// 当前画布环境检查（A16 C）前端聚合层。
// 数据来源：仅 GET /api/canvas/graphs/{id}/env-check（只读，读的是用户自己的图）。
//
// 后端语义（与示例基线完全分开，互不代表）：
//   - structure：图内结构判定——节点类型已知 + 视频节点「模式×必需端口」连线满足
//     （对齐 schema §3.3 / executors/video.py 运行前复检）；任何环境都可判。
//   - nodesLive / models：真实节点/模型判定（视频模式工作流模板 × ComfyUI
//     节点字典 object_info），仅桌面 live 双 flag 开启时后端才计算；
//     未开启时 models.status='unknown' + 可读 reason（只读、可解释的降级）。
//   - 响应不含 GPU / 路径 / Key / ComfyUI 地址等主机配置。
//
// verdict 文案（canvasVerdict）：可运行 / 缺节点 / 缺模型 / 结构可运行（模型未检测）。
//   缺节点优先于缺模型（先补连线再看模型）；overall='unknown' 仅出现在
//   结构完整但模型未检测（Web/降级）时。

export function canvasVerdict(res) {
  if (!res || !res.overall) return { cls: 'warn', text: '无法判断' }
  if (res.overall === 'missing') {
    if (res.structure?.verdict === 'missing') return { cls: 'bad', text: '缺节点' }
    if (res.models?.status === 'missing') return { cls: 'bad', text: '缺模型' }
    return { cls: 'bad', text: '缺节点' }   // nodesLive 缺失（防御性兜底）
  }
  if (res.overall === 'ok') return { cls: 'ok', text: '可运行' }
  // unknown：结构完整但模型未检测（Web / live 未开启的降级态，可解释见 message）
  return { cls: 'warn', text: '结构可运行（模型未检测）' }
}

// 拉取当前画布检查报告。401 → { authNeeded:true }；404（error_code=not_found，
// 图不存在/已删除）→ { notFound:true }；其他非 2xx 抛 Error（message 取响应体）。
export async function fetchCanvasCheck(graphId) {
  const res = await fetch('/api/canvas/graphs/' + encodeURIComponent(graphId)
    + '/env-check', { credentials: 'same-origin' })
  if (res.status === 401) return { authNeeded: true }
  const data = await res.json().catch(() => ({}))
  if (!res.ok) {
    if (res.status === 404 && data.error_code === 'not_found') return { notFound: true }
    const e = new Error(data.message || ('HTTP ' + res.status))
    e.status = res.status
    throw e
  }
  return { report: data }
}
