// 环境能力判定（A16 B）：live「真实检测」入口的可见性门控。
//
// 双保险，均不做端口嗅探：
//   1) DESKTOP_BUILD —— 构建期环境标志：仅桌面壳/本地入口的构建/运行模式
//      （`npm run dev:desktop` / `npm run build:desktop`，经 .env.desktop 注入
//      VITE_V6B_DESKTOP=1）为真；Web 构建（8507 Web 服务、5173 Web dev）不带
//      该标志，恒为 false → 永不显示 live 切换、也不发 capabilities 请求。
//   2) fetchEnvCaps() —— 接口能力判定：GET /api/desktop/env/capabilities
//      （后端按 V6B_DESKTOP_ENV / V6B_DESKTOP_LIVE 双 flag 返回 {env, live} 布尔；
//      零探测、零主机信息、零副作用）。404 / 网络失败一律按 {env:false,live:false}。
//
// 两者同时为真才显示 live 切换；live 请求本身仍可能 404/401/429（envLive 兜底）。

export const DESKTOP_BUILD = String(import.meta.env.VITE_V6B_DESKTOP || '') === '1'

export const CAPS_ENDPOINT = '/api/desktop/env/capabilities'

// 拉取后端环境能力（只回布尔）。任何失败 → { env:false, live:false }（保守降级）。
export async function fetchEnvCaps() {
  try {
    const res = await fetch(CAPS_ENDPOINT, { credentials: 'same-origin' })
    if (!res.ok) return { env: false, live: false }
    const data = await res.json().catch(() => ({}))
    return { env: !!data.env, live: !!data.live }
  } catch {
    return { env: false, live: false }
  }
}
