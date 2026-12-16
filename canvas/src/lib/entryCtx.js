// 七步页入口上下文（/canvas?project_id=&episode_no=）解析：
// 由 V6 七步页顶部「画布视图」按钮携带；画布端仅用于预选导入弹层的项目/集，
// 不参与图的保存/运行/计费。解析失败或缺少 project_id → null（画布照常空选起步）。
export function parseSevenCtx(search) {
  try {
    const q = new URLSearchParams(search || '')
    const pid = (q.get('project_id') || '').trim().slice(0, 64)
    if (!pid) return null
    const rawEp = q.get('episode_no')
    const ep = /^\d+$/.test(rawEp || '') ? Number.parseInt(rawEp, 10) : null
    return { projectId: pid, episodeNo: ep && ep > 0 ? ep : null }
  } catch {
    return null
  }
}
