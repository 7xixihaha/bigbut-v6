import { fileURLToPath } from 'node:url'
import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

// V6-B 画布前端（P1）：仅监听本机回环，API 经代理转发到 V6 开发服务（8505）。
// 不开公网端口；登录沿用 V6 会话 Cookie（同一 127.0.0.1 主机，Cookie 不分端口）。
// B2-D D1：新增 MPA 第二入口 env-report.html（桌面环境检测报告页，src-env/，
// 与画布页完全隔离）；/api/desktop 代理与 /api/canvas 同目标。
const r = p => fileURLToPath(new URL(p, import.meta.url))
const apiTarget = process.env.V6B_DEV_API || 'http://127.0.0.1:8505'

export default defineConfig({
  plugins: [vue()],
  server: {
    host: '127.0.0.1',
    port: 5173,
    strictPort: true,
    proxy: {
      '/api/canvas': {
        target: apiTarget,
        changeOrigin: true,
      },
      '/api/desktop': {
        target: apiTarget,
        changeOrigin: true,
      },
    },
  },
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    // MPA 双入口：index.html（画布）+ env-report.html（环境检测报告）
    rollupOptions: {
      input: {
        main: r('./index.html'),
        envReport: r('./env-report.html'),
      },
    },
  },
  // 前端单测（UI v2 起）：vitest + jsdom；只测组件/纯逻辑，不连真实后端。
  test: {
    environment: 'jsdom',
    globals: true,
    include: ['tests/**/*.test.js'],
  },
})
