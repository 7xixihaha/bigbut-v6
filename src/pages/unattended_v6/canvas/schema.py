# -*- coding: utf-8 -*-
"""画布运行时 schema 校验（P1）。

与 ``tests/v6b/test_p0_contracts.py`` 的 mini-validator 保持同一子集：
type / enum / required / properties / additionalProperties / items / maxItems /
minItems / minimum / maximum / pattern / $ref（仅本地 ``#/``）。
schema 文件来自 ``docs/v6b/schemas/``（P0 冻结契约），只依赖标准库。

图级规则（p0-node-and-graph-schema.md §5）：重复 id、断边、端口类型不匹配、环。
"""
import json
import os
import re

_HERE = os.path.dirname(os.path.abspath(__file__))
_DOCS = os.path.normpath(os.path.join(_HERE, '..', '..', '..', '..', 'docs', 'v6b'))


class SchemaValidationError(Exception):
    """schema/图规则校验失败；``message`` 人类可读中文，``code`` 对应 API error_code。"""

    def __init__(self, message, path='$', code='invalid_request'):
        super().__init__(message)
        self.message = message
        self.path = path
        self.code = code


def _load(name):
    with open(os.path.join(_DOCS, 'schemas', name), 'r', encoding='utf-8') as fh:
        return json.load(fh)


NODE_SCHEMA = _load('node.schema.json')
GRAPH_SCHEMA = _load('graph.schema.json')

_NODE_SCHEMA_PATH = os.path.normpath(os.path.join(_DOCS, 'schemas', 'node.schema.json'))

NODE_TYPES = ('text', 'image', 'video', 'audio', 'asset')
PORT_KINDS = {'text', 'image', 'video', 'audio', 'asset', 'any'}
PORT_ID_RE = re.compile(r'^[a-z_][a-z0-9_]{0,31}$')


def _type_ok(value, declared):
    kinds = declared if isinstance(declared, list) else [declared]
    for k in kinds:
        if k == 'object' and isinstance(value, dict):
            return True
        if k == 'array' and isinstance(value, list):
            return True
        if k == 'string' and isinstance(value, str):
            return True
        if k == 'integer' and isinstance(value, int) and not isinstance(value, bool):
            return True
        if k == 'number' and isinstance(value, (int, float)) and not isinstance(value, bool):
            return True
        if k == 'boolean' and isinstance(value, bool):
            return True
        if k == 'null' and value is None:
            return True
    return False


def validate(value, schema, root=None, path='$'):
    """按冻结 schema 子集校验；失败抛 ``SchemaValidationError``。"""
    root = root if root is not None else schema
    if '$ref' in schema:
        ref = schema['$ref']
        if ref.startswith('#/'):
            target = root
            for part in ref[2:].split('/'):
                try:
                    target = target[part]
                except (KeyError, TypeError):
                    raise SchemaValidationError('bad $ref %s' % ref, path)
            return validate(value, target, root, path)
        if ref.endswith('node.schema.json'):
            return validate(value, NODE_SCHEMA, NODE_SCHEMA, path)
        raise SchemaValidationError('unsupported $ref %s' % ref, path)
    if 'type' in schema and not _type_ok(value, schema['type']):
        raise SchemaValidationError('%s: 类型应为 %s' % (path, schema['type']), path)
    if 'enum' in schema and value not in schema['enum']:
        raise SchemaValidationError('%s: %r 不在允许值内' % (path, value), path)
    if 'pattern' in schema and isinstance(value, str) and not re.search(schema['pattern'], value):
        raise SchemaValidationError('%s: %r 不匹配格式' % (path, value), path)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if 'minimum' in schema and value < schema['minimum']:
            raise SchemaValidationError('%s: %r 小于最小值' % (path, value), path)
        if 'maximum' in schema and value > schema['maximum']:
            raise SchemaValidationError('%s: %r 大于最大值' % (path, value), path)
    if isinstance(value, list):
        if len(value) < schema.get('minItems', 0):
            raise SchemaValidationError('%s: 条目过少' % path, path)
        if len(value) > schema.get('maxItems', 10 ** 9):
            raise SchemaValidationError('%s: 条目过多' % path, path)
        if 'items' in schema:
            for i, item in enumerate(value):
                validate(item, schema['items'], root, '%s[%d]' % (path, i))
    if isinstance(value, dict):
        for key in schema.get('required', []):
            if key not in value:
                raise SchemaValidationError('%s: 缺少必填字段 %r' % (path, key), path)
        props = schema.get('properties', {})
        for key, sub in props.items():
            if key in value:
                validate(value[key], sub, root, '%s.%s' % (path, key))
        if schema.get('additionalProperties') is False:
            for key in value:
                if key not in props:
                    raise SchemaValidationError('%s: 不允许的字段 %r' % (path, key), path)
    return True


def params_def(node_type):
    """节点类型对应的 ``$defs/<type>Params``；未知类型抛错。"""
    try:
        return NODE_SCHEMA['$defs'][node_type + 'Params']
    except KeyError:
        raise SchemaValidationError('未知节点类型 %r' % node_type)


def validate_node(node):
    """完整节点校验：基础对象 + 端口 + 按类型绑定 params 定义。"""
    validate(node, NODE_SCHEMA)
    node_type = node.get('type')
    if node_type not in NODE_TYPES:
        raise SchemaValidationError('未知节点类型 %r' % node_type)
    for side in ('inputs', 'outputs'):
        for port in node.get(side) or []:
            if not PORT_ID_RE.match(port.get('id', '')):
                raise SchemaValidationError('%s 端口 id 非法: %r' % (side, port.get('id')))
            if port.get('kind') not in PORT_KINDS:
                raise SchemaValidationError('%s 端口类型非法: %r' % (side, port.get('kind')))
    validate(node.get('data', {}).get('params', {}), params_def(node_type))
    return True


def _edge_kinds(graph):
    """edge_id -> (source_kind, target_kind) 端口类型对。"""
    by_id = {n['id']: n for n in graph['nodes']}
    kinds = {}
    for n in by_id.values():
        for side, field in (('source', 'outputs'), ('target', 'inputs')):
            for port in n.get(field) or []:
                kinds[(n['id'], side, port['id'])] = port['kind']
    out = {}
    for e in graph.get('edges') or []:
        src = kinds.get((e['source'], 'source', e['source_port']))
        dst = kinds.get((e['target'], 'target', e['target_port']))
        out[e['id']] = (src, dst)
    return out


def validate_graph(graph, check_nodes=True):
    """完整图校验：graph schema + 每节点校验 + §5 图规则（DAG/断边/端口匹配/重复 id）。"""
    validate(graph, GRAPH_SCHEMA)
    ids_list = [n['id'] for n in graph['nodes']]
    if len(ids_list) != len(set(ids_list)):
        raise SchemaValidationError('图中存在重复节点 id')
    if check_nodes:
        for n in graph['nodes']:
            validate_node(n)
    known = set(ids_list)
    kinds = _edge_kinds(graph)
    for e in graph.get('edges') or []:
        if e['source'] not in known or e['target'] not in known:
            raise SchemaValidationError('连线 %s 引用了不存在的节点' % e['id'])
        src_kind, dst_kind = kinds.get(e['id'], (None, None))
        if src_kind is None or dst_kind is None:
            raise SchemaValidationError('连线 %s 引用了不存在的端口' % e['id'])
        if src_kind != dst_kind and 'any' not in (src_kind, dst_kind):
            raise SchemaValidationError(
                '连线 %s 端口类型不匹配：%s → %s' % (e['id'], src_kind, dst_kind),
                code='port_type_mismatch')
    # 无环（Kahn）
    indeg = {i: 0 for i in ids_list}
    adj = {i: [] for i in ids_list}
    for e in graph.get('edges') or []:
        adj[e['source']].append(e['target'])
        indeg[e['target']] += 1
    queue = [i for i, d in indeg.items() if d == 0]
    seen = 0
    while queue:
        cur = queue.pop()
        seen += 1
        for nxt in adj[cur]:
            indeg[nxt] -= 1
            if indeg[nxt] == 0:
                queue.append(nxt)
    if seen != len(ids_list):
        raise SchemaValidationError('图中存在环', code='graph_has_cycle')
    return True
