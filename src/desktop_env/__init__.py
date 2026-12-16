# -*- coding: utf-8 -*-
"""V6-B B2-D desktop environment detection (D0 POC + D1 hardening, CLI only).

Scope (DESKTOP_ENV.md §七 D0 + D1):
    - Windows/macOS/Linux read-only system probe with an EXPLICIT per-platform
      dispatch seam (``collect(platform_name=...)``; sys.platform is never
      monkeypatched globally). No installs, no downloads, no writes anywhere
      except an explicit ``--export`` path given by the user.
    - ComfyUI ``/system_stats`` + ``/object_info`` comparison (transport with an
      injectable HTTP callable so tests never touch the network).
    - ComfyUI API-format workflow analysis per DESKTOP_ENV.md §四.
    - D1 hardening: blocked reports carry a human-readable ``message``;
      any missing verdict pins ``overall`` to missing/blocked (never ok).
    - ``desktop_env.recall``: explicit-dependency recall validator for the
      D0 acceptance line "显式依赖召回 >= 90%" (mock/injectable transport,
      stdout only). object_info sources: full pull (default) / ``--per-node``
      (collect class_type union, fetch one type per request — real ComfyUI
      full payload can reach several MB over slow tunnels) /
      ``--object-info-file`` (snapshot replay, zero HTTP).

NOT in D0/D1 (do not wire yet):
    - No HTTP routes in the V6 app beyond the W5-A synthetic-data report route
      (future: /api/desktop/env/*, DESKTOP_ENV.md §六).
    - Feature flag wiring stays out; the future flag name is ``V6B_B2D``; when
      the desktop shell phase (B2.1 / D1+) lands, gate these code paths behind
      it the same way ``V6B_CANVAS`` gates the canvas API.

Stdlib only. Everything in this package is read-only detection:
first detect, then repair; never silently install or download anything.
"""

__version__ = "0.3.0"

import os

#: Directory holding the five hand-written synthetic workflow fixtures.
FIXTURES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
