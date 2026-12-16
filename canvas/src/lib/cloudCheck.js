// 桌面端云端可用性检测：GET /api/desktop/env/cloud-check（只读探活，无需额外参数）。
export async function fetchCloudCheck() {
  try {
    const res = await fetch('/api/desktop/env/cloud-check', { credentials: 'same-origin' })
    const data = await res.json().catch(() => ({}))
    if (!res.ok || !data.ok) {
      return { state: data.error_code === 'unauthorized' ? 'authNeeded' : 'error',
               message: data.message || ('HTTP ' + res.status) }
    }
    return {
      state: 'ok',
      overall: data.overall || 'down',
      targets: Array.isArray(data.targets) ? data.targets : [],
    }
  } catch (e) {
    return { state: 'error', message: (e && e.message) || String(e) }
  }
}
