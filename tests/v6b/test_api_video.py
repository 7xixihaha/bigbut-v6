# -*- coding: utf-8 -*-
"""API 平台视频后端单测：零真实网络、零等待（5s 轮询打桩）。"""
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

from pages.unattended_v6.canvas.executors import api_video  # noqa: E402

MP4 = b'\x00\x00\x00\x18ftypisom' + b'v6-api-video'


class _Resp:
    def __init__(self, payload=b''):
        self.payload = payload

    def read(self):
        return self.payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class ApiVideoTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='v6b-api-video-')
        self.old = {k: os.environ.get(k) for k in (
            'V6B_VIDEO_API', 'V6B_VIDEO_API_BASE', 'V6B_VIDEO_API_KEY',
            'V6B_VIDEO_API_MODEL', 'BB_LLM_CONFIG')}
        os.environ['V6B_VIDEO_API'] = '1'
        os.environ['V6B_VIDEO_API_BASE'] = 'http://api.test/v1'
        os.environ['V6B_VIDEO_API_KEY'] = 'sk-test'
        os.environ['V6B_VIDEO_API_MODEL'] = 'agnes-video-2.5-flash'

    def tearDown(self):
        for k, v in self.old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_success_submit_poll_download(self):
        calls = []

        def fake(req, timeout=0):
            calls.append(req.full_url)
            if req.full_url.endswith('/video/generations'):
                return _Resp(json.dumps({'task_id': 'task_1', 'status': 'queued'}).encode())
            if req.full_url.endswith('/video/generations/task_1'):
                return _Resp(json.dumps({'data': {
                    'status': 'SUCCESS',
                    'data': {'seconds': '5', 'metadata': {'url': 'https://cdn.test/v.mp4'}},
                }}).encode())
            return _Resp(MP4)

        with mock.patch.object(api_video.urllib.request, 'urlopen', side_effect=fake), \
                mock.patch.object(api_video.time, 'sleep', return_value=None):
            out = api_video.generate_video('cat', dest_dir=self.tmp,
                                           filename_prefix='v1', duration=5)
        self.assertTrue(out['ok'], out)
        self.assertEqual(out['task_id'], 'task_1')
        self.assertTrue(out['video_path'].endswith('.mp4'))
        with open(out['video_path'], 'rb') as fh:
            self.assertEqual(fh.read(), MP4)
        self.assertTrue(any('v.mp4' in u for u in calls))

    def test_failed_task(self):
        def fake(req, timeout=0):
            if req.full_url.endswith('/video/generations'):
                return _Resp(json.dumps({'task_id': 'task_2'}).encode())
            return _Resp(json.dumps({'data': {
                'status': 'FAILED', 'fail_reason': 'upstream busy'}}).encode())

        with mock.patch.object(api_video.urllib.request, 'urlopen', side_effect=fake), \
                mock.patch.object(api_video.time, 'sleep', return_value=None):
            out = api_video.generate_video('cat', dest_dir=self.tmp)
        self.assertFalse(out['ok'])
        self.assertIn('upstream busy', out['message'])

    def test_missing_key(self):
        os.environ['V6B_VIDEO_API_KEY'] = ''
        os.environ['BB_LLM_CONFIG'] = ''
        out = api_video.generate_video('cat', dest_dir=self.tmp)
        self.assertFalse(out['ok'])
        self.assertEqual(out['error_code'], 'config_missing')

    def test_enabled(self):
        self.assertTrue(api_video.enabled())
        os.environ.pop('V6B_VIDEO_API')
        self.assertTrue(api_video.enabled())
        os.environ.pop('V6B_VIDEO_API_BASE')
        self.assertFalse(api_video.enabled())


if __name__ == '__main__':
    unittest.main()
