# -*- coding: utf-8 -*-
"""V6-B canvas launcher helper (open-source preview).

Two modes, both bind to 127.0.0.1 only:

1. Application mode (recommended, needs NiceGUI):
   ``python v6/run_v6.py`` -> http://127.0.0.1:8504/canvas
2. Development fallback (when NiceGUI is unavailable):
   ``python canvas/dev_server.py`` -> http://127.0.0.1:8520/

Usage::

    python canvas/start.py            # auto-select mode
    python canvas/start.py --check    # print selected mode/env only
    python canvas/start.py --port N   # dev fallback port override
"""
import argparse
import importlib.util
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def main():
    ap = argparse.ArgumentParser(description='V6-B canvas launcher (open-source preview)')
    ap.add_argument('--check', action='store_true',
                    help='print selected mode and environment, then exit')
    ap.add_argument('--port', type=int, default=None,
                    help='dev fallback port (default 8520)')
    args = ap.parse_args()

    os.environ.setdefault('V6B_CANVAS', '1')
    os.environ.setdefault('V6B_DESKTOP_ENV', '1')
    os.environ.setdefault('BB_HOST', '127.0.0.1')
    os.environ.setdefault('BB_DATA_ROOT', os.path.join(ROOT, 'data'))

    if importlib.util.find_spec('nicegui') is not None:
        mode = 'app'
        url = 'http://127.0.0.1:%s/canvas' % (os.environ.get('BB_PORT') or '8504')
        cmd = [sys.executable, os.path.join(ROOT, 'v6', 'run_v6.py')]
        extra = []
    else:
        mode = 'dev'
        port = str(args.port) if args.port else '8520'
        url = 'http://127.0.0.1:%s/' % port
        cmd = [sys.executable, os.path.join(HERE, 'dev_server.py')]
        extra = ['--port', port]

    print('[canvas-start] V6B_CANVAS=%s BB_DATA_ROOT=%s'
          % (os.environ.get('V6B_CANVAS'), os.environ.get('BB_DATA_ROOT')),
          flush=True)
    print('[canvas-start] mode=%s url=%s' % (mode, url), flush=True)
    if args.check:
        return 0
    try:
        return subprocess.call(cmd + extra, cwd=ROOT)
    except KeyboardInterrupt:
        return 130


if __name__ == '__main__':
    sys.exit(main())
