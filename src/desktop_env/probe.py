# -*- coding: utf-8 -*-
"""Read-only system probe with EXPLICIT per-platform dispatch (D1, stdlib only).

D1 (DESKTOP_ENV.md §七/§八) requires Windows/macOS/Linux to run from ONE code
base. Platform differences are handled through an explicit dispatch seam —
never by globally monkeypatching ``sys.platform``:

- :func:`collect` (and every platform-sensitive helper) takes ``platform_name``
  which defaults to ``sys.platform``; tests inject ``'win32'`` / ``'darwin'``
  / ``'linux'`` to drive any branch from any host (fixture-level verification
  for branches the local machine cannot run natively).
- Subprocess-based queries (GPU, ComfyUI CLI lookup) go through an injectable
  ``run(cmd, timeout)`` seam defaulting to :func:`subprocess.run` with an
  argument array and ``shell=False`` (DESKTOP_ENV §六: never a shell string).
- Every collector swallows its own errors and degrades to ``None`` / "unknown"
  instead of raising: the probe must never crash the caller and never write to
  disk or the registry. All query subcommands are pure reads.

Per-platform differences (listed explicitly, per D1):

+-------------+------------------------------+--------------------------+-----------------------------+
| platform    | ComfyUI install candidates   | executable query         | GPU query                   |
+-------------+------------------------------+--------------------------+-----------------------------+
| win32       | ``%USERPROFILE%\\ComfyUI``,  | ``where comfyui``        | ``nvidia-smi -L``           |
|             | ``%USERPROFILE%\\Documents\\ |                          |                             |
|             | ComfyUI``, ``%USERPROFILE%\\ |                          |                             |
|             | Desktop\\ComfyUI``,          |                          |                             |
|             | ``C:\\ComfyUI``              |                          |                             |
+-------------+------------------------------+--------------------------+-----------------------------+
| darwin      | ``~/ComfyUI``,               | ``which comfyui``        | ``system_profiler           |
|             | ``~/Documents/ComfyUI``,     |                          | SPDisplaysDataType -json``  |
|             | ``/Applications/ComfyUI``,   |                          | (Metal; failure silently    |
|             | ``/opt/ComfyUI``             |                          | degrades to "unknown")      |
+-------------+------------------------------+--------------------------+-----------------------------+
| linux       | ``~/ComfyUI``,               | ``which comfyui``        | ``nvidia-smi -L``           |
|             | ``~/Documents/ComfyUI``,     |                          |                             |
|             | ``/opt/ComfyUI``,            |                          |                             |
|             | ``/srv/ComfyUI``             |                          |                             |
+-------------+------------------------------+--------------------------+-----------------------------+

``nvidia-smi -L`` is a pure query subcommand and works identically on every
platform where an NVIDIA driver exists; darwin uses ``system_profiler`` as its
primary GPU source (Metal) and degrades to "unknown" on any failure.
Install-directory candidates are checked with read-only ``os.path.isdir`` only.
"""

import ctypes
import json
import os
import platform
import re
import shutil
import subprocess
import sys

#: Subprocess timeout for the nvidia-smi presence check (seconds).
_NVIDIA_SMI_TIMEOUT = 4.0

#: Subprocess timeout for system_profiler (can be slower than nvidia-smi).
_SYSTEM_PROFILER_TIMEOUT = 6.0

#: Explicit platform dispatch keys. Any other value (e.g. "freebsd") degrades
#: gracefully: RAM None, GPU "unknown", ComfyUI lookups None — never a crash.
_KNOWN_PLATFORMS = ("win32", "darwin", "linux")

#: Candidate ComfyUI installation directories per platform, in priority order.
#: ``%VAR%`` is expanded from the environment, ``~/`` from the user home.
#: Checked read-only (``os.path.isdir``) — never created, never written.
_COMFY_DIR_CANDIDATES = {
    "win32": (
        "%USERPROFILE%\\ComfyUI",
        "%USERPROFILE%\\Documents\\ComfyUI",
        "%USERPROFILE%\\Desktop\\ComfyUI",
        "C:\\ComfyUI",
    ),
    "darwin": (
        "~/ComfyUI",
        "~/Documents/ComfyUI",
        "/Applications/ComfyUI",
        "/opt/ComfyUI",
    ),
    "linux": (
        "~/ComfyUI",
        "~/Documents/ComfyUI",
        "/opt/ComfyUI",
        "/srv/ComfyUI",
    ),
}

#: Executable query used to locate a ComfyUI CLI per platform
#: (``where`` is the Windows builtin, ``which`` the POSIX one).
_COMFY_CLI_QUERY = {
    "win32": ("where", "comfyui"),
    "darwin": ("which", "comfyui"),
    "linux": ("which", "comfyui"),
}

_UNKNOWN = "unknown"

_ENV_VAR_RE = re.compile(r"%([A-Za-z_][A-Za-z0-9_]*)%")


def _normalize_platform(platform_name):
    """Resolve the explicit dispatch key: argument wins, else ``sys.platform``."""
    if platform_name is None:
        return sys.platform
    return str(platform_name)


def _default_run(cmd, timeout):
    """Real subprocess runner (argument array, never a shell string)."""
    return subprocess.run(
        list(cmd), capture_output=True, timeout=timeout, shell=False)


def _win_total_ram_bytes():
    """Total physical RAM via GlobalMemoryStatusEx (win32 branch only).

    The branch selection itself lives in :func:`_ram_bytes`; this function only
    implements the Win32 query and degrades to ``None`` on any error (so cross
    injection on a non-Windows host, where ``ctypes.windll`` is absent, is safe).
    """
    try:
        # MEMORYSTATUSEX per Win32 docs; dwLength must be set before the call.
        class _MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        stat = _MEMORYSTATUSEX()
        stat.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
            return int(stat.ullTotalPhys)
    except Exception:  # pragma: no cover - depends on host OS quirks
        pass
    return None


def _posix_total_ram_bytes():
    """Best-effort total RAM on POSIX via sysconf (no external tools)."""
    try:
        page = os.sysconf("SC_PAGE_SIZE")
        count = os.sysconf("SC_PHYS_PAGES")
        return int(page) * int(count)
    except Exception:  # pragma: no cover - non-Linux POSIX / restricted envs
        return None


def _ram_bytes(platform_name):
    """Dispatch RAM collection on the EXPLICIT platform key (test seam)."""
    if platform_name == "win32":
        return _win_total_ram_bytes()
    if platform_name in ("darwin", "linux"):
        return _posix_total_ram_bytes()
    return None


def _bytes_to_gb(nbytes):
    if not nbytes or nbytes <= 0:
        return None
    return round(nbytes / (1000 ** 3), 2)


def _disk_free_gb(path):
    """Free bytes at ``path`` rounded to GB, or None if unusable."""
    try:
        if path and not os.path.exists(path):
            return None
        usage = shutil.disk_usage(path or os.getcwd())
        return _bytes_to_gb(usage.free)
    except Exception:  # pragma: no cover - exotic drives / permission errors
        return None


def _decode_stdout(proc):
    """Best-effort utf-8 decode of a completed process' stdout."""
    out = getattr(proc, "stdout", b"") or b""
    if isinstance(out, bytes):
        out = out.decode("utf-8", "replace")
    return out


def _gpu_nvidia(run):
    """GPU list via ``nvidia-smi -L`` (query only). Absent -> unknown."""
    try:
        proc = run(["nvidia-smi", "-L"], _NVIDIA_SMI_TIMEOUT)
    except Exception:  # runner errors (FileNotFoundError, timeout, fakes)
        return {"vendor": _UNKNOWN, "devices": [], "status": _UNKNOWN,
                "reason": "nvidia-smi not found or failed; GPU status unknown"}
    if getattr(proc, "returncode", 1) != 0:
        return {"vendor": _UNKNOWN, "devices": [], "status": _UNKNOWN,
                "reason": "nvidia-smi exited with code %s"
                          % getattr(proc, "returncode", "?")}
    devices = []
    for line in _decode_stdout(proc).splitlines():
        line = line.strip()
        # Lines look like: "GPU 0: NVIDIA GeForce RTX 3080 (UUID: GPU-xxxx)"
        if line.lower().startswith("gpu"):
            devices.append(line)
    if not devices:
        return {"vendor": _UNKNOWN, "devices": [], "status": _UNKNOWN,
                "reason": "nvidia-smi returned no GPU entries"}
    return {"vendor": "nvidia", "devices": devices, "status": "ok", "reason": None}


def _gpu_apple(run):
    """GPU list via ``system_profiler SPDisplaysDataType -json`` (darwin only).

    Reports Metal-capable GPUs. ANY failure (missing tool, non-zero exit, bad
    JSON, no entries) silently degrades to "unknown" — never raises (D1 spec).
    """
    try:
        proc = run(["system_profiler", "SPDisplaysDataType", "-json"],
                   _SYSTEM_PROFILER_TIMEOUT)
    except Exception:  # runner errors (FileNotFoundError, timeout, fakes)
        return {"vendor": _UNKNOWN, "devices": [], "status": _UNKNOWN,
                "reason": "system_profiler not found or failed; Metal GPU "
                          "status unknown"}
    if getattr(proc, "returncode", 1) != 0:
        return {"vendor": _UNKNOWN, "devices": [], "status": _UNKNOWN,
                "reason": "system_profiler exited with code %s"
                          % getattr(proc, "returncode", "?")}
    try:
        data = json.loads(_decode_stdout(proc))
        entries = data["SPDisplaysDataType"]
        if not isinstance(entries, list):
            raise ValueError("SPDisplaysDataType is not a list")
    except Exception:
        return {"vendor": _UNKNOWN, "devices": [], "status": _UNKNOWN,
                "reason": "system_profiler returned unparseable output; Metal "
                          "GPU status unknown"}
    devices = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        model = entry.get("sppci_model") or entry.get("_name") or "GPU"
        family = entry.get("spdisplays_metalfamily")
        devices.append("%s [metal: %s]" % (model, family)
                       if family else str(model))
    if not devices:
        return {"vendor": _UNKNOWN, "devices": [], "status": _UNKNOWN,
                "reason": "system_profiler returned no display entries"}
    return {"vendor": "apple", "devices": devices, "status": "ok", "reason": None}


def _gpu_info(platform_name=None, run=None):
    """Dispatch the GPU query on the EXPLICIT platform key.

    ``run(cmd, timeout)`` is injectable (tests pass fakes; production leaves it
    as ``None`` for the real :func:`_default_run`).
    """
    plat = _normalize_platform(platform_name)
    runner = run or _default_run
    if plat == "darwin":
        return _gpu_apple(runner)
    if plat in ("win32", "linux"):
        return _gpu_nvidia(runner)
    return {"vendor": _UNKNOWN, "devices": [], "status": _UNKNOWN,
            "reason": "no GPU query defined for platform %r" % plat}


def _expand_candidate(raw, environ, home):
    """Expand one candidate spec (``~/...`` or ``%VAR%\\...``) to an abs path."""
    if raw.startswith("~"):
        parts = [p for p in raw[1:].replace("\\", "/").split("/") if p]
        return os.path.normpath(os.path.join(home, *parts))
    def _sub(match):
        return environ.get(match.group(1), match.group(0))
    return os.path.normpath(_ENV_VAR_RE.sub(_sub, raw))


def _comfy_dir_candidates(platform_name=None, environ=None, home=None):
    """Read-only check of the per-platform ComfyUI install candidates.

    Returns ``[{"path": <abs>, "exists": bool}, ...]`` in priority order.
    Only ``os.path.isdir`` is used — directories are never created or written.
    ``environ`` / ``home`` are injectable so tests drive every platform branch
    without touching real user directories.
    """
    plat = _normalize_platform(platform_name)
    env = os.environ if environ is None else environ
    if home is None:
        home = os.path.expanduser("~")
    out = []
    for raw in _COMFY_DIR_CANDIDATES.get(plat, ()):
        path = _expand_candidate(raw, env, home)
        try:
            exists = os.path.isdir(path)
        except Exception:  # pragma: no cover - exotic paths
            exists = False
        out.append({"path": path, "exists": exists})
    return out


def _which_comfy(platform_name=None, run=None):
    """Locate a ``comfyui`` executable: ``where`` on win32, ``which`` elsewhere.

    Returns the first stdout line (candidate path) or ``None`` on any failure —
    absence of the CLI is a normal, silent outcome (read-only detection).
    """
    plat = _normalize_platform(platform_name)
    cmd = _COMFY_CLI_QUERY.get(plat)
    if not cmd:
        return None
    runner = run or _default_run
    try:
        proc = runner(list(cmd), _NVIDIA_SMI_TIMEOUT)
    except Exception:  # runner errors (FileNotFoundError, timeout, fakes)
        return None
    if getattr(proc, "returncode", 1) != 0:
        return None
    lines = _decode_stdout(proc).strip().splitlines()
    first = lines[0].strip() if lines else ""
    return first or None


def collect(comfy_path=None, platform_name=None, run=None):
    """Run the full read-only probe and return a JSON-serialisable dict.

    ``comfy_path`` (optional): a configured ComfyUI installation path whose
    drive free space is also reported. Never written to.

    ``platform_name``: explicit dispatch key (default ``sys.platform``); tests
    inject ``'win32'`` / ``'darwin'`` / ``'linux'`` — sys.platform is never
    monkeypatched globally.

    ``run``: injectable subprocess runner (see :func:`_gpu_info`).

    The ``os`` block always describes the REAL host (``platform`` module); the
    dispatch seam only selects which *collector branches* run. Per-platform
    full-output samples live in ``fixtures/platform_*.json`` (synthetic).
    """
    plat = _normalize_platform(platform_name)
    total_ram = _ram_bytes(plat)
    return {
        "os": {
            "system": platform.system() or _UNKNOWN,
            "release": platform.release() or _UNKNOWN,
            "version": platform.version() or _UNKNOWN,
            "machine": platform.machine() or _UNKNOWN,
            "platform": platform.platform(),
        },
        "python": {"version": platform.python_version()},
        "cpu": {"logicalCores": os.cpu_count()},
        "memory": {"totalGB": _bytes_to_gb(total_ram)},
        "disk": {
            "currentDriveFreeGB": _disk_free_gb(None),
            "comfyPathFreeGB": _disk_free_gb(comfy_path) if comfy_path else None,
        },
        "gpu": _gpu_info(plat, run=run),
        "comfyDirs": _comfy_dir_candidates(plat),
        "comfyCli": _which_comfy(plat, run=run),
    }
