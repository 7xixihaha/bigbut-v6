# -*- coding: utf-8 -*-
"""节点类型注册表（P1）。

P0 契约 §节点五类的机器化：与 ``schemas/node.schema.json`` 的 ``$defs`` 一一对应
（契约测试强制一致）。``points_default`` 为提案价（Owner 待确认，
实扣门控见 ``billing.py``）；价格权威来源仍是 ``tool_catalog.TOOLS[].points``，
``billing.points_for()`` 会在可导入时优先读 catalog。
"""
from .schema import NODE_TYPES

def _port(pid, kind, label='', required=False, multi=False, max_=None):
    p = {'id': pid, 'kind': kind}
    if label:
        p['label'] = label
    if required:
        p['required'] = True
    if multi:
        p['multi'] = True
    if max_ is not None:
        p['max'] = max_
    return p


def _params_ref(t):
    return {'$ref': 'node.schema.json#/$defs/%sParams' % t}


NODE_TYPES_REGISTRY = {
    'text': {
        'title': '文本生成', 'category': 'text', 'tool_key': 'storyboard',
        'points_default': 20,  # 提案价：借 storyboard 档，Owner 待确认
        'params_schema': _params_ref('text'),
        'inputs': [_port('prompt', 'text', '上游文本', multi=True, max_=8)],
        'outputs': [_port('out', 'text', '生成文本')],
    },
    'image': {
        'title': '图片生成', 'category': 'image', 'tool_key': 'image',
        'points_default': 10,
        'params_schema': _params_ref('image'),
        'inputs': [_port('prompt', 'text', '提示词', multi=True, max_=8),
                   _port('refs', 'image', '参考图', multi=True, max_=3)],
        'outputs': [_port('out', 'image', '生成图片')],
    },
    'video': {
        'title': '视频生成', 'category': 'video', 'tool_key': 'video',
        'points_default': 50,
        'params_schema': _params_ref('video'),
        'inputs': [_port('prompt', 'text', '提示词', multi=True, max_=8),
                   _port('first_frame', 'image', '首帧'),
                   _port('last_frame', 'image', '尾帧'),
                   _port('ref_audio', 'audio', '参考音频'),
                   _port('ref_video', 'video', '参考视频')],
        'outputs': [_port('out', 'video', '生成视频')],
    },
    'audio': {
        'title': '语音合成', 'category': 'audio', 'tool_key': 'tts',
        'points_default': 5,
        'params_schema': _params_ref('audio'),
        'inputs': [_port('text', 'text', '朗读文本', multi=True, max_=8)],
        'outputs': [_port('out', 'audio', '生成音频')],
    },
    'asset': {
        'title': '资产引用', 'category': 'asset', 'tool_key': '',
        'points_default': 0,
        'params_schema': _params_ref('asset'),
        'inputs': [],
        'outputs': [_port('out', 'any', '引用资产')],
    },
}

assert tuple(sorted(NODE_TYPES_REGISTRY)) == tuple(sorted(NODE_TYPES))


def get(node_type):
    return NODE_TYPES_REGISTRY.get(node_type)


def api_view():
    """``GET /api/canvas/node-types`` 响应体（契约 p0-api-contract.md §3）。"""
    out = []
    for t in NODE_TYPES:
        e = NODE_TYPES_REGISTRY[t]
        out.append({
            'type': t,
            'title': e['title'],
            'category': e['category'],
            'points_default': e['points_default'],
            'params_schema': e['params_schema'],
            'inputs': e['inputs'],
            'outputs': e['outputs'],
        })
    return out
