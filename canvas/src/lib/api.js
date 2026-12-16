// /api/canvas/* 封装：扁平 {ok,...} 响应；错误抛 {status, error_code, message, ...rest}。
async function req(method, url, body) {
  const opt = { method, credentials: 'same-origin', headers: {} }
  if (body !== undefined) {
    opt.headers['Content-Type'] = 'application/json'
    opt.body = JSON.stringify(body)
  }
  const res = await fetch(url, opt)
  let data = {}
  try { data = await res.json() } catch { /* 空响应体（如资产流） */ }
  if (!res.ok) {
    const e = new Error(data.message || ('HTTP ' + res.status))
    e.status = res.status
    e.error_code = data.error_code || ''
    Object.assign(e, data)
    throw e
  }
  return data
}

export const api = {
  nodeTypes: () => req('GET', '/api/canvas/node-types'),
  listGraphs: (limit = 20) =>
    req('GET', '/api/canvas/graphs?limit=' + encodeURIComponent(limit)),
  createGraph: body => req('POST', '/api/canvas/graphs', body),
  getGraph: id => req('GET', '/api/canvas/graphs/' + encodeURIComponent(id)),
  saveGraph: (id, body) => req('PUT', '/api/canvas/graphs/' + encodeURIComponent(id), body),
  deleteGraph: id => req('DELETE', '/api/canvas/graphs/' + encodeURIComponent(id)),
  runGraph: (id, node_ids = null) =>
    req('POST', '/api/canvas/graphs/' + encodeURIComponent(id) + '/run', { node_ids }),
  getRun: runId => req('GET', '/api/canvas/runs/' + encodeURIComponent(runId)),
  cancelRun: runId => req('POST', '/api/canvas/runs/' + encodeURIComponent(runId) + '/cancel'),
  estimatePost: (nodes, node_ids = null) =>
    req('POST', '/api/canvas/estimate', { nodes, node_ids }),
  // 七步 → 画布单向桥接 v1（SEVEN_CANVAS_BRIDGE §2）
  sevenProjects: () => req('GET', '/api/canvas/seven-step/projects'),
  importSevenStep: body => req('POST', '/api/canvas/import/seven-step', body),
  assetUrl: assetId => '/api/canvas/assets/' + encodeURIComponent(assetId) + '/content',
}
