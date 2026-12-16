// 前端单测共享夹具：模拟 /api/canvas/node-types 返回的节点注册表（端口 id 与
// 服务端 registry.py 一致：out / prompt / refs / first_frame / text …）。
// 各测试文件通过 vi.mock('../src/lib/api') 注入，loadRegistry() 即可离线装载。
export const REGISTRY_FIXTURE = {
  node_types: [
    { type: 'text', title: '文本', points_default: 1,
      inputs: [],
      outputs: [{ id: 'out', kind: 'text', label: '生成文本' }] },
    { type: 'image', title: '图像', points_default: 4,
      inputs: [{ id: 'prompt', kind: 'text', label: '提示词', multi: true, max: 8 },
               { id: 'refs', kind: 'image', label: '参考图', multi: true, max: 3 }],
      outputs: [{ id: 'out', kind: 'image', label: '生成图片' }] },
    { type: 'video', title: '视频', points_default: 20,
      inputs: [{ id: 'prompt', kind: 'text', label: '提示词', multi: true, max: 8 },
               { id: 'first_frame', kind: 'image', label: '首帧' },
               { id: 'last_frame', kind: 'image', label: '尾帧' },
               { id: 'ref_audio', kind: 'audio', label: '参考音频' },
               { id: 'ref_video', kind: 'video', label: '参考视频' }],
      outputs: [{ id: 'out', kind: 'video', label: '生成视频' }] },
    { type: 'audio', title: '音频', points_default: 2,
      inputs: [{ id: 'text', kind: 'text', label: '朗读文本', multi: true, max: 8 }],
      outputs: [{ id: 'out', kind: 'audio', label: '生成音频' }] },
    { type: 'asset', title: '资产', points_default: 0,
      inputs: [],
      outputs: [{ id: 'out', kind: 'any', label: '引用资产' }] },
  ],
}
