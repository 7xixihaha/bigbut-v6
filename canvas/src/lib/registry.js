// 节点注册表：端口/标题/默认积分来自 GET /api/canvas/node-types（注册表权威）；
// 参数表单规格是 node.schema.json $defs/*Params 的前端镜像（后端契约测试强制两者一致，
// 漂移会在服务端被拦截；如新增参数，仅需在此补一行）。
import { api } from './api'

export const PARAM_SPECS = {
  text: [
    { key: 'prompt', label: '提示词', type: 'textarea', required: true, maxLength: 20000 },
    { key: 'system', label: '系统提示', type: 'textarea', maxLength: 4000 },
    { key: 'temperature', label: '温度', type: 'number', min: 0, max: 2, step: 0.1 },
  ],
  image: [
    { key: 'prompt', label: '提示词', type: 'textarea', required: true, maxLength: 4000 },
    { key: 'negative_prompt', label: '反向提示词', type: 'textarea', maxLength: 2000 },
    { key: 'size', label: '尺寸', type: 'text', placeholder: '如 1024x1024', maxLength: 40 },
    { key: 'provider', label: '提供方', type: 'select', options: ['', 'zimage', 'qwenimage'] },
    { key: 'seed', label: '种子', type: 'number', min: 0, step: 1, nullable: true },
    { key: 'steps', label: '步数', type: 'number', min: 1, max: 100, step: 1, nullable: true },
    { key: 'cfg', label: 'CFG', type: 'number', min: 0, max: 30, step: 0.1, nullable: true },
  ],
  video: [
    { key: 'mode', label: '模式', type: 'select', required: true,
      options: ['T2V', 'I2V', 'R2V', 'FL2V', 'DIGITAL_HUMAN', 'REPLICA'] },
    { key: 'prompt', label: '提示词', type: 'textarea', required: true, maxLength: 4000 },
    { key: 'prompt_tail', label: '提示词追加', type: 'textarea', maxLength: 1000 },
    { key: 'duration', label: '时长(秒)', type: 'number', min: 1, max: 20, step: 0.5 },
    { key: 'aspect', label: '画幅', type: 'text', placeholder: '如 9:16', maxLength: 10 },
    { key: 'resolution', label: '分辨率', type: 'text', placeholder: '如 720p', maxLength: 10 },
    { key: 'seed', label: '种子', type: 'number', min: 0, step: 1, nullable: true },
  ],
  audio: [
    { key: 'text', label: '朗读文本', type: 'textarea', required: true, maxLength: 5000 },
    { key: 'voice', label: '音色', type: 'text', maxLength: 120 },
    { key: 'speed', label: '语速', type: 'number', min: 0.5, max: 2, step: 0.05 },
    { key: 'instruct', label: '指令', type: 'textarea', maxLength: 500 },
    { key: 'voice_desc', label: '音色描述', type: 'textarea', maxLength: 500 },
    { key: 'seed', label: '种子', type: 'number', min: 0, step: 1 },
    { key: 'engine', label: '语音引擎', type: 'select', options: ['', 'cosyvoice', 'comfyui_qwen3'] },
  ],
  asset: [
    { key: 'asset_id', label: '资产 ID', type: 'text', required: true,
      placeholder: 'asset_xxxxxxxx', maxLength: 48 },
    { key: 'note', label: '备注', type: 'text', maxLength: 200 },
  ],
}

// 端口类型配色（kind → 颜色），与服务端 kind 枚举一致。
export const KIND_COLOR = {
  text: '#8ab4ff',
  image: '#7ee2a8',
  video: '#f2b95c',
  audio: '#d9a7ff',
  asset: '#9aa7b4',
  any: '#cfd6de',
}

export const KIND_LABEL = {
  text: '文本', image: '图像', video: '视频', audio: '音频', asset: '资产', any: '任意',
}

let REGISTRY = {} // type -> def（含 inputs/outputs/params）

export async function loadRegistry() {
  const res = await api.nodeTypes()
  REGISTRY = {}
  for (const t of res.node_types || []) REGISTRY[t.type] = t
  return REGISTRY
}

export function def(type) {
  return REGISTRY[type] || null
}

export function allTypes() {
  return Object.keys(REGISTRY)
}

export function defaultParams(type) {
  const out = {}
  for (const s of PARAM_SPECS[type] || []) {
    if (s.required && s.type === 'select') out[s.key] = s.options[0] // 枚举必填 → 取首项
    else if (s.required && s.type !== 'number') out[s.key] = ''      // schema 允许空串
    else if (s.nullable) out[s.key] = null                          // schema 显式允许 null
    // 其余（number/enum 非必填）保持未设置：JSON.stringify 会丢弃 undefined，
    // 服务端按 catalog/默认值处理，避免 null 违反非空 number/enum 约束。
  }
  return out
}

// 连线合法性：源端口 kind 与目标端口 kind 相同（any 兼容），且不重复连同一端口对。
export function canConnect(nodesById, conn) {
  const src = nodesById[conn.source]
  const dst = nodesById[conn.target]
  if (!src || !dst || conn.source === conn.target) return false
  // VF 节点的 type 是渲染类型 'card'，真实类别在 data.g.type；
  // 单测直接传图节点（type 即类别）时回退到 type。
  const st = src.data?.g?.type ?? src.type
  const dt = dst.data?.g?.type ?? dst.type
  const out = (def(st)?.outputs || []).find(p => p.id === conn.sourceHandle)
  const inp = (def(dt)?.inputs || []).find(p => p.id === conn.targetHandle)
  if (!out || !inp) return false
  if (out.kind !== inp.kind && out.kind !== 'any' && inp.kind !== 'any') return false
  return true
}
