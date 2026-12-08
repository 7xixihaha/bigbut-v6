# -*- coding: utf-8 -*-
"""Public V6 pages package.

V6 lives here; legacy page modules live under src/vendor/legacy/pages and are
merged into this package's search path so that imports such as
``pages.unattended.logic`` keep working without shadowing ``pages``.
"""
import os

_here = os.path.dirname(os.path.abspath(__file__))
_legacy = os.path.abspath(os.path.join(_here, '..', 'vendor', 'legacy', 'pages'))
if os.path.isdir(_legacy) and _legacy not in __path__:
    __path__.append(_legacy)
