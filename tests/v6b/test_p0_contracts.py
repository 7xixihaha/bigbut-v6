# -*- coding: utf-8 -*-
"""V6-B canvas contract tests (P0).

Stdlib-only (unittest + json): no new dependencies, per p0-reuse-map.md §4.

Validates:
1. example nodes validate against docs/v6b/schemas/node.schema.json
   (base object + per-type $defs/<type>Params binding)
2. example graph validates against docs/v6b/schemas/graph.schema.json
   plus graph rules from p0-node-and-graph-schema.md §5
3. invalid fixtures are rejected (cycle detection, port mismatch, dup ids,
   unknown type, missing required params)
4. idempotency key construction matches p0-billing.md §2
"""
import copy
import json
import os
import re
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
DOCS = os.path.normpath(os.path.join(HERE, '..', '..', 'docs', 'v6b'))
NODE_SCHEMA = os.path.join(DOCS, 'schemas', 'node.schema.json')
GRAPH_SCHEMA = os.path.join(DOCS, 'schemas', 'graph.schema.json')

ID_RE = re.compile(r'^(node|graph|edge|run)_[0-9a-f]{12,32}$')
PORT_ID_RE = re.compile(r'^[a-z_][a-z0-9_]{0,31}$')
ASSET_RE = re.compile(r'^asset_[0-9a-f]{8,40}$')

PORT_KINDS = {'text', 'image', 'video', 'audio', 'asset', 'any'}
NODE_TYPES = ('text', 'image', 'video', 'audio', 'asset')


# ---------------------------------------------------------------- mini validator
class SchemaError(AssertionError):
    pass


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
    """Supports the schema subset used by docs/v6b/schemas/*.json:
    type, enum, required, properties, additionalProperties, items, maxItems,
    minItems, minimum, maximum, pattern, $ref (local #/... and sibling file)."""
    root = root if root is not None else schema
    if '$ref' in schema:
        ref = schema['$ref']
        if ref.startswith('#/'):
            target = root
            for part in ref[2:].split('/'):
                target = target[part]
            return validate(value, target, root, path)
        if ref.endswith('node.schema.json'):
            return validate(value, NODE_SCHEMA_OBJ, NODE_SCHEMA_OBJ, path)
        raise SchemaError('unsupported $ref %s at %s' % (ref, path))
    if 'type' in schema and not _type_ok(value, schema['type']):
        raise SchemaError('%s: expected type %s' % (path, schema['type']))
    if 'enum' in schema and value not in schema['enum']:
        raise SchemaError('%s: %r not in enum %s' % (path, value, schema['enum']))
    if 'pattern' in schema and isinstance(value, str) and not re.search(schema['pattern'], value):
        raise SchemaError('%s: %r fails pattern %s' % (path, value, schema['pattern']))
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if 'minimum' in schema and value < schema['minimum']:
            raise SchemaError('%s: %r < minimum' % (path, value))
        if 'maximum' in schema and value > schema['maximum']:
            raise SchemaError('%s: %r > maximum' % (path, value))
    if isinstance(value, list):
        if len(value) < schema.get('minItems', 0):
            raise SchemaError('%s: too few items' % path)
        if len(value) > schema.get('maxItems', 10 ** 9):
            raise SchemaError('%s: too many items' % path)
        if 'items' in schema:
            for i, item in enumerate(value):
                validate(item, schema['items'], root, '%s[%d]' % (path, i))
    if isinstance(value, dict):
        for key in schema.get('required', []):
            if key not in value:
                raise SchemaError('%s: missing required %r' % (path, key))
        props = schema.get('properties', {})
        for key, sub in props.items():
            if key in value:
                validate(value[key], sub, root, '%s.%s' % (path, key))
        if schema.get('additionalProperties') is False:
            for key in value:
                if key not in props:
                    raise SchemaError('%s: unexpected key %r' % (path, key))
    return True


def load(path):
    with open(path, 'r', encoding='utf-8') as fh:
        return json.load(fh)


NODE_SCHEMA_OBJ = load(NODE_SCHEMA)
GRAPH_SCHEMA_OBJ = load(GRAPH_SCHEMA)


# ---------------------------------------------------------------- helpers
def check_ports(node):
    for side in ('inputs', 'outputs'):
        for port in node.get(side, []):
            if not PORT_ID_RE.match(port['id']):
                raise SchemaError('%s port id %r' % (side, port['id']))
            if port['kind'] not in PORT_KINDS:
                raise SchemaError('%s port kind %r' % (side, port['kind']))


def check_node(node):
    validate(node, NODE_SCHEMA_OBJ)
    check_ports(node)
    params_def = NODE_SCHEMA_OBJ['$defs'][node['type'] + 'Params']
    validate(node['data'].get('params', {}), params_def)


def edge_kind(graph, edge, side):
    node = next(n for n in graph['nodes'] if n['id'] == edge[side])
    port_id = edge[side + '_port']
    field = 'outputs' if side == 'source' else 'inputs'
    return next(p['kind'] for p in node[field] if p['id'] == port_id)


def check_graph(graph):
    validate(graph, GRAPH_SCHEMA_OBJ)
    ids = [n['id'] for n in graph['nodes']]
    if len(ids) != len(set(ids)):
        raise SchemaError('duplicate node ids')
    known = set(ids)
    for edge in graph['edges']:
        if edge['source'] not in known or edge['target'] not in known:
            raise SchemaError('edge %s references missing node' % edge['id'])
        k_src, k_dst = edge_kind(graph, edge, 'source'), edge_kind(graph, edge, 'target')
        if k_src != k_dst and 'any' not in (k_src, k_dst):
            raise SchemaError('edge %s kind mismatch %s->%s' % (edge['id'], k_src, k_dst))
    # acyclic (Kahn)
    indeg = {i: 0 for i in ids}
    adj = {i: [] for i in ids}
    for e in graph['edges']:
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
    if seen != len(ids):
        raise SchemaError('graph has a cycle')


def node(nid, ntype, params, inputs=(), outputs=()):
    return {'id': nid, 'type': ntype, 'position': {'x': 0, 'y': 0},
            'data': {'title': ntype, 'params': params, 'status': 'idle'},
            'inputs': list(inputs), 'outputs': list(outputs)}


TXT_IN = [{'id': 'prompt', 'kind': 'text', 'required': False}]
TXT_OUT = [{'id': 'out', 'kind': 'text'}]
IMG_IN = [{'id': 'prompt', 'kind': 'text', 'required': False},
          {'id': 'refs', 'kind': 'image', 'multi': True, 'max': 3}]
IMG_OUT = [{'id': 'out', 'kind': 'image'}]
VID_IN = [{'id': 'prompt', 'kind': 'text', 'required': False},
          {'id': 'first_frame', 'kind': 'image'},
          {'id': 'last_frame', 'kind': 'image'},
          {'id': 'ref_audio', 'kind': 'audio'},
          {'id': 'ref_video', 'kind': 'video'}]
VID_OUT = [{'id': 'out', 'kind': 'video'}]
AUD_IN = [{'id': 'text', 'kind': 'text', 'required': False}]
AUD_OUT = [{'id': 'out', 'kind': 'audio'}]
AST_OUT = [{'id': 'out', 'kind': 'any'}]


def sample_nodes():
    return [
        node('node_' + 'a' * 16, 'text', {'prompt': '写一个开头'},
             TXT_IN, TXT_OUT),
        node('node_' + 'b' * 16, 'image',
             {'prompt': '黄昏屋顶', 'provider': 'zimage', 'size': '1024x1024'},
             IMG_IN, IMG_OUT),
        node('node_' + 'c' * 16, 'image',
             {'prompt': '换成夜景', 'provider': 'qwenimage'},
             IMG_IN, IMG_OUT),
        node('node_' + 'd' * 16, 'video',
             {'mode': 'I2V', 'prompt': '镜头推进', 'duration': 5},
             VID_IN, VID_OUT),
        node('node_' + 'e' * 16, 'audio',
             {'text': '旁白：黄昏。', 'speed': 1.0}, AUD_IN, AUD_OUT),
        node('node_' + 'f' * 16, 'asset', {'asset_id': 'asset_' + '0' * 12},
             [], AST_OUT),
    ]


def sample_graph():
    a, b = sample_nodes()[0], sample_nodes()[1]
    return {
        'id': 'graph_' + '1' * 16, 'project_id': 'proj_demo', 'version': 1,
        'nodes': [a, b],
        'edges': [{'id': 'edge_' + '2' * 16, 'source': a['id'],
                   'source_port': 'out', 'target': b['id'],
                   'target_port': 'prompt'}],
        'viewport': {'x': 0, 'y': 0, 'zoom': 1},
    }


# ---------------------------------------------------------------- tests
class TestNodeSchema(unittest.TestCase):
    def test_all_five_types_validate(self):
        for n in sample_nodes():
            check_node(n)

    def test_bad_type_rejected(self):
        n = sample_nodes()[0]
        n['type'] = 'three_d'
        with self.assertRaises(SchemaError):
            check_node(n)

    def test_bad_id_rejected(self):
        n = sample_nodes()[1]
        n['id'] = 'node_ZZZ'
        with self.assertRaises(SchemaError):
            check_node(n)

    def test_missing_required_param_rejected(self):
        n = node('node_' + 'c' * 16, 'image', {'provider': 'zimage'}, IMG_IN, IMG_OUT)
        with self.assertRaises(SchemaError):
            check_node(n)

    def test_unknown_param_rejected(self):
        n = sample_nodes()[4]
        n['data']['params']['oops'] = 1
        with self.assertRaises(SchemaError):
            check_node(n)

    def test_bad_port_kind_rejected(self):
        # deepcopy：sample_nodes 复用模块级端口常量（TXT_IN 等），
        # 就地变异会永久污染后续测试（曾致 discovery 顺序下 p1 校验用例报 float）。
        n = copy.deepcopy(sample_nodes()[0])
        n['inputs'][0]['kind'] = 'float'
        with self.assertRaises(SchemaError):
            check_node(n)

    def test_params_defs_match_registry_shape(self):
        # every node type must have a $defs/<type>Params entry (node-types registry binding)
        for t in NODE_TYPES:
            self.assertIn(t + 'Params', NODE_SCHEMA_OBJ['$defs'])


class TestGraphSchema(unittest.TestCase):
    def test_sample_graph_valid(self):
        check_graph(sample_graph())

    def test_cycle_rejected(self):
        g = sample_graph()
        a, b = g['nodes']
        g['edges'].append({'id': 'edge_' + '3' * 16, 'source': b['id'],
                           'source_port': 'out', 'target': a['id'],
                           'target_port': 'prompt'})
        with self.assertRaises(SchemaError):
            check_graph(g)

    def test_port_mismatch_rejected(self):
        g = sample_graph()
        a, b = g['nodes']
        g['edges'][0]['target_port'] = 'refs'  # image port fed by text out
        with self.assertRaises(SchemaError):
            check_graph(g)

    def test_dangling_edge_rejected(self):
        g = sample_graph()
        g['edges'][0]['target'] = 'node_' + 'f' * 16
        with self.assertRaises(SchemaError):
            check_graph(g)

    def test_duplicate_node_id_rejected(self):
        g = sample_graph()
        g['nodes'][1]['id'] = g['nodes'][0]['id']
        with self.assertRaises(SchemaError):
            check_graph(g)

    def test_unknown_key_rejected(self):
        g = sample_graph()
        g['oops'] = 1
        with self.assertRaises(SchemaError):
            check_graph(g)


class TestBillingKey(unittest.TestCase):
    def test_idem_key_fits_ref_column(self):
        run_id, node_id = 'run_' + 'a' * 16, 'node_' + 'b' * 16
        key = '%s:%s' % (run_id, node_id)
        self.assertLessEqual(len(key), 64)
        self.assertEqual(key.count(':'), 1)

    def test_canvas_ids_match_schema_pattern(self):
        for pre in ('run', 'node', 'graph', 'edge'):
            self.assertTrue(ID_RE.match('%s_%s' % (pre, '0' * 16)))


if __name__ == '__main__':
    unittest.main(verbosity=2)
