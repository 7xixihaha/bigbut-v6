# -*- coding: utf-8 -*-
"""API 平台图片后端（/v1/images/generations）单测：零真实网络。"""
import base64
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
APP = os.path.join(ROOT, 'src')
for p in (APP, ROOT):
    if p not in sys.path:
        sys.path.insert(0, p)

from pages.unattended_v6.canvas.executors import api_image  # noqa: E402

PNG = b'\x89PNG\r\n\x1a\n' + b'api-image-test'


class _Resp:
    def __init__(self, payload=b'', status=200):
        self.payload = payload
        self.status = status

    def read(self):
        return self.payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class ApiImageTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='v6b-api-image-')
        self.old = {k: os.environ.get(k) for k in (
            'V6B_IMAGE_API', 'V6B_IMAGE_API_BASE', 'V6B_IMAGE_API_KEY',
            'V6B_IMAGE_API_MODEL', 'BB_LLM_CONFIG')}
        os.environ['V6B_IMAGE_API'] = '1'
        os.environ['V6B_IMAGE_API_BASE'] = 'http://api.test/v1'
        os.environ['V6B_IMAGE_API_KEY'] = 'sk-test'

    def tearDown(self):
        for k, v in self.old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_enabled(self):
        self.assertTrue(api_image.enabled())
        os.environ.pop('V6B_IMAGE_API')
        self.assertTrue(api_image.enabled())  # base 显式设置也算
        os.environ.pop('V6B_IMAGE_API_BASE')
        self.assertFalse(api_image.enabled())

    def test_b64_success(self):
        body = json.dumps({'data': [{'b64_json': base64.b64encode(PNG).decode()}]}).encode()
        with mock.patch.object(api_image.urllib.request, 'urlopen',
                               return_value=_Resp(body)):
            out = api_image.generate_image('cat', dest_dir=self.tmp,
                                           filename_prefix='p1')
        self.assertTrue(out['ok'], out)
        self.assertTrue(os.path.isfile(out['image_path']))
        with open(out['image_path'], 'rb') as fh:
            self.assertEqual(fh.read(), PNG)

    def test_url_success(self):
        body = json.dumps({'data': [{'url': 'https://cdn.test/x.png'}]}).encode()
        calls = []

        def fake(req, timeout=0):
            calls.append(req.full_url)
            if req.full_url.endswith('/images/generations'):
                return _Resp(body)
            return _Resp(PNG)

        with mock.patch.object(api_image.urllib.request, 'urlopen', side_effect=fake):
            out = api_image.generate_image('cat', dest_dir=self.tmp,
                                           filename_prefix='p2')
        self.assertTrue(out['ok'], out)
        self.assertEqual(len(calls), 2)
        self.assertTrue(calls[1].endswith('x.png'))

    def test_missing_key(self):
        os.environ['V6B_IMAGE_API_KEY'] = ''
        os.environ['BB_LLM_CONFIG'] = ''
        out = api_image.generate_image('cat', dest_dir=self.tmp)
        self.assertFalse(out['ok'])
        self.assertEqual(out['error_code'], 'config_missing')

    def test_bad_response(self):
        with mock.patch.object(api_image.urllib.request, 'urlopen',
                               return_value=_Resp(b'{}')):
            out = api_image.generate_image('cat', dest_dir=self.tmp)
        self.assertFalse(out['ok'])
        self.assertEqual(out['error_code'], 'upstream_error')


if __name__ == '__main__':
    unittest.main()
