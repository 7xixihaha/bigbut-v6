# -*- coding: utf-8 -*-
"""[V6 原生认证包] 平台用户库：SQLite 为主 + MySQL 可选（首页登录 / 注册 / 后台管理的数据层）。

设计口径（沿用老平台，SQLite 表结构/哈希口径逐字保持）：
- 默认 SQLite 单文件 <BB_DATA_ROOT>/auth.db，单机版不需要装 MySQL；
- 若配置显式指定 MySQL 且连通，则用 MySQL（同一套表结构、同一套 SQL 口径）；
- 密码只存哈希（PBKDF2-HMAC-SHA256，标准库，无第三方依赖），任何接口不回显明文；
- 会话：登录发 token（随机 32 字节），库里只存 token 的 sha256，30 天过期；
- 权限：按「侧栏功能组」授权（PAGE_GROUPS），role=admin 恒为全部并额外可进后台管理；
  未知页面键一律放行（fail-open）——避免新增页面被误锁死。

与老平台 utils.user_db 的差异（只改依赖，不改数据口径）：
- 数据目录取 BB_DATA_ROOT，缺省 <PROJECT_ROOT>/data（PROJECT_ROOT = BB_V6_ROOT 或本包上溯 5 级）；
- 配置文件缺省 <PROJECT_ROOT>/config/auth_db.json，可用 BB_AUTH_DB_CONFIG 覆盖；
- 初始管理员提示文件写到 <BB_DATA_ROOT>/admin_bootstrap.txt（不再写源码树）；
- 老平台「功能卡」core.cards 改成可注入钩子 set_card_hook(fn)，默认无卡（返回 False），
  不 import 任何 core.*；
- 新增 reset_connection() 供测试/热切换数据目录使用。

对外 API（全部为模块级函数，失败不抛致命异常，返回 (ok, msg) 或 None）：
    ensure_ready()                 建表 + 首个管理员引导（幂等）
    status_text()                  一行状态（供设置页/后台显示）
    create_user / set_password / set_role / set_perms / set_status / delete_user
    list_users / get_user
    login / logout / resolve_session / mint_session / purge_expired_sessions
    can(user, page_key)            权限判定
    audit / list_audit
"""
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

try:  # 包内导入（正常路径）
    from . import secret_box as _secret_box
except ImportError:  # 兼容把本目录直接塞进 sys.path 的用法
    import secret_box as _secret_box  # type: ignore

# ============ 路径（不依赖老平台 bb_roots） ============
_PKG_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.abspath(os.path.expanduser(
    (os.environ.get('BB_V6_ROOT') or '').strip()
    or os.path.join(_PKG_DIR, '..', '..', '..', '..', '..')))


def data_root() -> str:
    """数据根：BB_DATA_ROOT 优先；缺省 <PROJECT_ROOT>/data。"""
    env = (os.environ.get('BB_DATA_ROOT') or '').strip()
    if env:
        return os.path.abspath(os.path.expanduser(env))
    return os.path.join(PROJECT_ROOT, 'data')


def config_file() -> str:
    """认证配置路径（读/写同一个文件）：BB_AUTH_DB_CONFIG 优先。

    缺省顺序：
      1. <PROJECT_ROOT>/config/auth_db.json（原生包自己的位置，写回用这个）；
      2. <PROJECT_ROOT>/src/vendor/legacy/config/auth_db.json（V6 现有运行时副本；
         老 utils.user_db 读的就是它——只作为只读兜底，避免直接替换后游客权限口径变化）；
      3. 都没有 → 返回第 1 项（首次 save_cfg 时创建）。
    """
    env = (os.environ.get('BB_AUTH_DB_CONFIG') or '').strip()
    if env:
        return os.path.abspath(os.path.expanduser(env))
    native = os.path.join(PROJECT_ROOT, 'config', 'auth_db.json')
    legacy = os.path.join(PROJECT_ROOT, 'src', 'vendor', 'legacy', 'config', 'auth_db.json')
    if os.path.isfile(native):
        return native
    if os.path.isfile(legacy):
        return legacy
    return native


CONFIG_FILE = config_file()   # 兼容常量（导入时快照；运行期以 config_file() 为准）

SESSION_DAYS = 30
PBKDF2_ROUNDS = 120_000


def admin_bootstrap_path() -> str:
    """首个管理员随机密码的提示文件（放数据目录，不写源码树）。"""
    return os.path.join(data_root(), 'admin_bootstrap.txt')


# ============ 权限组（后台管理里给用户勾的就是这些） ============
# key -> (中文名, [该组覆盖的页面键...])；页面键与工作台的 page_manager.show('x') 一致。
PAGE_GROUPS: Dict[str, Tuple[str, tuple]] = {
    'video': ('视频生成（文生/图生/参考生）', (
        'minimax_t2v', 'minimax_t2v_fast', 'minimax_chain_t2v', 'minimax_chain_t2v_speed',
        'minimax_screenwriter', 'minimax_i2v', 'minimax_i2v_fast', 'minimax_chain_i2v',
        'minimax_chain_i2v_speed', 'minimax_r2v', 'minimax_r2v_fast', 'minimax_chain_r2v',
        'minimax_storyboard', 'minimax_storyboard_pro', 'minimax_ref_video_test')),
    'human': ('数字人', (
        'minimax_human', 'minimax_human_fast', 'minimax_human_multi_fast',
        'minimax_loop_human', 'minimax_loop_human_fast', 'minimax_loop_human_multi')),
    'scail2': ('动作迁移 / 角色替换', (
        'home', 'scail2_action', 'scail2_loop_action', 'scail2_code_loop',
        'scail2_replacement', 'scail2_loop_replacement', 'scail2_code_loop_replacement')),
    'image': ('图片生成（文生图/图生图/本地出图）', (
        'gpt2_t2i', 'gpt2_i2i', 'ideogram4_t2i', 'zimage', 'klein')),
    'tools': ('其它工具（提示词工坊/编排等）', ('tools', 'orchestration', 'prompt_workshop')),
    'unattended': ('无人值守', ('unattended',)),
    'spatial': ('空间工坊', ('spatial',)),
    'fitting': ('风格试衣间', ('fitting',)),
    'world': ('无限世界观', ('world',)),
    'writer': ('AI 写作台', ('writer',)),
    'api_lab': ('API 测试台', ('api_lab',)),
    'node_center': ('云端任务中心（算力调度）', ('node_center',)),
    'zhongmeng': ('中盟（漫剧工作台）', ('zhongmeng',)),
    'resources': ('资源库 / 资产库 / 按钮控制台', ('resources', 'assets_lib', 'button_console')),
    'console': ('任务控制台 / GPU 队列监控', ('task_console', 'gen_settings')),
    'test': ('测试中心（TTS 测试/反推/后期/外部服务）', (
        'tts_test', 'test_center', 'external_services', 'openmontage', 'qwenvl_caption', 'mage_vl')),
    'fmt': ('格式化标准', ('fmt_std',)),
    'settings': ('设置（含 API 密钥，敏感）', ('settings',)),
}
ALL_PERMS = ['*']

# 侧栏「行文字」-> 权限组：前端 JS 按文字精确匹配隐藏行（只认这些字面量，
# 匹配不上就不隐藏 = fail-open；真正的拦截在服务端 show_page / 路由守卫）。
SIDEBAR_LABELS: Dict[str, tuple] = {
    'video': ('文生视频', '图生视频', '参考生视频'),
    'human': ('数字人',),
    'scail2': ('首页', '动作迁移-快速出片', '动作迁移-全自动', '动作迁移-逐段输出',
               '角色替换-快速出片', '角色替换-全自动', '角色替换-逐段输出'),
    'image': ('图片处理', 'Ideogram 4', 'ZIMAGE', 'AI 工具'),
    'tools': ('实用工具', '全自动制片', '提示词工具'),
    'resources': ('资源管理', '指令总台', '我的资产库'),
    'console': ('任务控制台', '生成参数'),
    'test': ('TTS 调试台', '测试中心', '外部服务', 'OpenMontage', '视觉反推测试',
             '微软识别', '小说写作'),
    'fmt': ('格式化标准',),
    'unattended': ('无人值守',),
    'spatial': ('空间工坊',),
    'fitting': ('风格试衣间',),
    'world': ('无限世界观',),
    'writer': ('AI 写作台',),
    'api_lab': ('API 测试台',),
    'node_center': ('云端任务中心',),
    'zhongmeng': ('漫剧工作台',),
    'settings': ('设置',),
}

# 侧栏「分组标题」-> 覆盖的权限组（全隐藏时才隐藏标题）
SIDEBAR_HEADERS: Dict[str, tuple] = {
    'H3 视频工作台': ('video', 'human', 'scail2'),
    '动作迁移': ('scail2',),
    '角色替换': ('scail2',),
    '其他工具': ('image', 'tools'),
}


def hide_sidebar_labels(perms: Optional[List[str]]) -> List[str]:
    """按生效权限算出要隐藏的侧栏行文字；全开返回空表。"""
    if not perms or '*' in perms:
        return []
    out: List[str] = []
    for gk, labels in SIDEBAR_LABELS.items():
        if gk not in perms:
            out.extend(labels)
    return out


def hide_sidebar_headers(perms: Optional[List[str]]) -> List[str]:
    """按生效权限算出要隐藏的侧栏分组标题（该组下所有权限组都不可见才隐藏）。"""
    if not perms or '*' in perms:
        return []
    out: List[str] = []
    for hk, groups in SIDEBAR_HEADERS.items():
        if all(g not in perms for g in groups):
            out.append(hk)
    return out


def all_groups() -> List[str]:
    return list(PAGE_GROUPS.keys())


def group_of_page(page_key: str) -> Optional[str]:
    """页面键 -> 权限组 key；不在表里返回 None（未知页面放行）。"""
    for gk, (_label, pages) in PAGE_GROUPS.items():
        if page_key in pages:
            return gk
    return None


def group_label(gk: str) -> str:
    if gk == '*':
        return '全部功能'
    item = PAGE_GROUPS.get(gk)
    return item[0] if item else gk


# ============ 配置 ============
_CFG_CACHE: Dict[str, Any] = {}
_CFG_MTIME = [0.0]
_CFG_SRC = ['']


def _env(k: str, d: str = '') -> str:
    return (os.environ.get(k) or d).strip()


def load_cfg() -> dict:
    """读 auth_db.json（mtime 热更新）+ 环境变量覆盖。

    原生包默认 engine=sqlite（V6 是单机/本地运行，不主动尝试连云端 MySQL）；
    若配置文件或 BB_DB_ENGINE 显式给了 mysql，则按 MySQL 连接（失败仍落 SQLite）。
    """
    mtime = 0.0
    path = config_file()
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        mtime = 0.0
    if _CFG_CACHE and _CFG_SRC[0] == path and mtime == _CFG_MTIME[0]:
        return _CFG_CACHE
    cfg: Dict[str, Any] = {}
    try:
        with open(path, 'r', encoding='utf-8') as f:
            cfg = json.load(f) or {}
    except Exception:
        cfg = {}
    if not isinstance(cfg, dict):
        cfg = {}
    cfg.setdefault('engine', 'sqlite')
    cfg.setdefault('host', '127.0.0.1')
    cfg.setdefault('port', 3306)
    cfg.setdefault('user', 'v6')
    cfg.setdefault('password', '')
    cfg.setdefault('database', 'v6')
    cfg.setdefault('admin_password', '')
    cfg.setdefault('guest_perms', ['*'])
    cfg.setdefault('default_user_perms', ['*'])
    # 环境变量覆盖（部署机用环境变量给库密码，别写进代码）
    if _env('BB_DB_ENGINE'):
        cfg['engine'] = _env('BB_DB_ENGINE')
    if _env('BB_DB_HOST'):
        cfg['host'] = _env('BB_DB_HOST')
    if _env('BB_DB_PORT'):
        cfg['port'] = _env('BB_DB_PORT')
    if _env('BB_DB_USER'):
        cfg['user'] = _env('BB_DB_USER')
    if _env('BB_DB_PASSWORD'):
        cfg['password'] = _env('BB_DB_PASSWORD')
    if _env('BB_DB_NAME'):
        cfg['database'] = _env('BB_DB_NAME')
    if _env('BB_ADMIN_PASSWORD'):
        cfg['admin_password'] = _env('BB_ADMIN_PASSWORD')
    _CFG_CACHE.clear()
    _CFG_CACHE.update(cfg)
    _CFG_MTIME[0] = mtime
    _CFG_SRC[0] = path
    return cfg


def save_cfg(cfg: dict) -> None:
    """写回配置（后台管理里改游客权限/库地址用）。

    只合并到**文件原内容**上——环境变量覆盖的字段（库密码、管理员密码等）不回写文件，
    否则会把环境里的口令落到配置里。
    """
    raw: Dict[str, Any] = {}
    path = config_file()
    try:
        with open(path, 'r', encoding='utf-8') as f:
            raw = json.load(f) or {}
    except Exception:
        raw = {}
    if not isinstance(raw, dict):
        raw = {}
    raw.update(cfg or {})
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(raw, f, ensure_ascii=False, indent=1)
        _CFG_MTIME[0] = 0.0  # 下次强制重读
        _CFG_SRC[0] = ''
    except Exception as e:
        print(f'[user_db] 配置写入失败: {e}')


def sqlite_path() -> str:
    root = data_root()
    try:
        os.makedirs(root, exist_ok=True)
    except Exception:
        pass
    return os.path.join(root, 'auth.db')


# ============ 连接（MySQL / SQLite 同一套调用口径） ============
_LOCK = threading.RLock()
_READY = [False]
_DB = None  # type: Optional[_Db]
_STATE: Dict[str, Any] = {'engine': '', 'detail': '', 'error': '', 'bootstrapped': False}


class _Db:
    """薄封装：execute/query 用 '?' 占位；MySQL 自动翻成 '%s'。"""

    def __init__(self) -> None:
        self.engine = 'sqlite'
        self.conn = None
        self._is_mysql = False

    def connect(self) -> None:
        cfg = load_cfg()
        want = str(cfg.get('engine') or 'sqlite').lower()
        if want in ('mysql', 'auto'):
            try:
                import pymysql  # noqa: F401
                self.conn = pymysql.connect(
                    host=str(cfg.get('host') or '127.0.0.1'),
                    port=int(cfg.get('port') or 3306),
                    user=str(cfg.get('user') or ''),
                    password=str(cfg.get('password') or ''),
                    database=str(cfg.get('database') or ''),
                    charset='utf8mb4', autocommit=True, connect_timeout=6)
                self.engine = 'mysql'
                self._is_mysql = True
                _STATE['engine'] = 'mysql'
                _STATE['detail'] = 'MySQL %s:%s/%s' % (cfg.get('host'), cfg.get('port'), cfg.get('database'))
                return
            except Exception as e:
                if want == 'mysql':
                    # 显式指定 MySQL 却连不上：报清楚，但仍然落到 SQLite 保证平台可用
                    print(f'[user_db] MySQL 连接失败（转 SQLite 兜底）: {e}')
                else:
                    print(f'[user_db] 未启用/未连通 MySQL（{e}）→ SQLite 兜底')
        import sqlite3
        path = sqlite_path()
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.engine = 'sqlite'
        self._is_mysql = False
        _STATE['engine'] = 'sqlite'
        _STATE['detail'] = 'SQLite %s' % path

    def execute(self, sql: str, params=()) -> int:
        if self._is_mysql:
            sql = sql.replace('?', '%s')
        with _LOCK:
            cur = self.conn.cursor()
            try:
                cur.execute(sql, params)
                n = cur.rowcount
                try:
                    self.conn.commit()
                except Exception:
                    pass
                return n
            finally:
                try:
                    cur.close()
                except Exception:
                    pass

    def query(self, sql: str, params=()) -> List[dict]:
        if self._is_mysql:
            sql = sql.replace('?', '%s')
        with _LOCK:
            cur = self.conn.cursor()
            try:
                cur.execute(sql, params)
                rows = cur.fetchall() or []
                if not rows:
                    return []
                cols = [d[0] for d in (cur.description or [])]
                return [dict(zip(cols, r)) for r in rows]
            finally:
                try:
                    cur.close()
                except Exception:
                    pass


def _db() -> Optional[_Db]:
    global _DB
    with _LOCK:
        if _DB is not None:
            return _DB
        d = _Db()
        try:
            d.connect()
        except Exception as e:
            _STATE['error'] = str(e)
            print(f'[user_db] 连接失败: {e}')
            return None
        _DB = d
        return _DB


def reset_connection() -> None:
    """关闭并清空连接/建表缓存（测试用；也用于运行时切换 BB_DATA_ROOT）。"""
    global _DB
    with _LOCK:
        if _DB is not None and getattr(_DB, 'conn', None) is not None:
            try:
                _DB.conn.close()
            except Exception:
                pass
        _DB = None
        _READY[0] = False
        _STATE.update({'engine': '', 'detail': '', 'error': '', 'bootstrapped': False})
        _CFG_CACHE.clear()
        _CFG_MTIME[0] = 0.0
        _CFG_SRC[0] = ''


_SCHEMA_SQLITE = (
    """CREATE TABLE IF NOT EXISTS bb_users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username VARCHAR(64) NOT NULL UNIQUE,
        password_hash VARCHAR(255) NOT NULL,
        role VARCHAR(16) NOT NULL DEFAULT 'user',
        perms TEXT,
        status INTEGER NOT NULL DEFAULT 1,
        created_at VARCHAR(32),
        last_login VARCHAR(32)
    )""",
    """CREATE TABLE IF NOT EXISTS bb_sessions (
        token_hash VARCHAR(64) PRIMARY KEY,
        user_id INTEGER NOT NULL,
        created_at VARCHAR(32),
        expires_at INTEGER NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS bb_identities (
        provider VARCHAR(32) NOT NULL,
        external_id VARCHAR(191) NOT NULL,
        username VARCHAR(64) NOT NULL,
        status INTEGER NOT NULL DEFAULT 1,
        note VARCHAR(255),
        created_at VARCHAR(32),
        updated_at VARCHAR(32),
        PRIMARY KEY (provider, external_id)
    )""",
    """CREATE TABLE IF NOT EXISTS bb_login_tickets (
        token_hash VARCHAR(64) PRIMARY KEY,
        provider VARCHAR(32) NOT NULL,
        external_id VARCHAR(191) NOT NULL,
        username_hint VARCHAR(64),
        created_at INTEGER NOT NULL,
        expires_at INTEGER NOT NULL,
        used_at INTEGER
    )""",
    """CREATE TABLE IF NOT EXISTS bb_auth_nonces (
        provider VARCHAR(32) NOT NULL,
        nonce_hash VARCHAR(64) NOT NULL,
        seen_at INTEGER NOT NULL,
        PRIMARY KEY (provider, nonce_hash)
    )""",
    """CREATE TABLE IF NOT EXISTS bb_audit (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ts VARCHAR(32), actor VARCHAR(64), action VARCHAR(64), detail TEXT
    )""",
    # 用户自带模型（BYO）：每个用户一张配置行；api_key 走 secret_box 加密，绝不存明文。
    # 按用途分别设 API（username + purpose 联合主键）；每个平台用户可绑自己的平台账号。
    """CREATE TABLE IF NOT EXISTS bb_user_platform (
        username VARCHAR(191) PRIMARY KEY,
        platform_user VARCHAR(191),
        platform_pass_enc TEXT,
        note VARCHAR(255),
        updated_at VARCHAR(32)
    )""",
    """CREATE TABLE IF NOT EXISTS bb_user_llm_fn (
        username VARCHAR(191) NOT NULL,
        purpose VARCHAR(32) NOT NULL,
        provider VARCHAR(64),
        base_url VARCHAR(255),
        model VARCHAR(255),
        temperature REAL,
        max_tokens INTEGER,
        enabled INTEGER NOT NULL DEFAULT 1,
        api_key_enc TEXT,
        updated_at VARCHAR(32),
        PRIMARY KEY (username, purpose)
    )""",
    """CREATE TABLE IF NOT EXISTS bb_user_llm (
        username VARCHAR(64) PRIMARY KEY,
        provider VARCHAR(64),
        base_url VARCHAR(255),
        model VARCHAR(255),
        temperature REAL,
        max_tokens INTEGER,
        enabled INTEGER NOT NULL DEFAULT 1,
        api_key_enc TEXT,
        updated_at VARCHAR(32)
    )""",
)

_SCHEMA_MYSQL = (
    """CREATE TABLE IF NOT EXISTS bb_users (
        id INT AUTO_INCREMENT PRIMARY KEY,
        username VARCHAR(64) NOT NULL UNIQUE,
        password_hash VARCHAR(255) NOT NULL,
        role VARCHAR(16) NOT NULL DEFAULT 'user',
        perms TEXT,
        status INT NOT NULL DEFAULT 1,
        created_at VARCHAR(32),
        last_login VARCHAR(32)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""",
    """CREATE TABLE IF NOT EXISTS bb_sessions (
        token_hash VARCHAR(64) PRIMARY KEY,
        user_id INT NOT NULL,
        created_at VARCHAR(32),
        expires_at BIGINT NOT NULL
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""",
    """CREATE TABLE IF NOT EXISTS bb_identities (
        provider VARCHAR(32) NOT NULL,
        external_id VARCHAR(191) NOT NULL,
        username VARCHAR(64) NOT NULL,
        status INT NOT NULL DEFAULT 1,
        note VARCHAR(255),
        created_at VARCHAR(32),
        updated_at VARCHAR(32),
        PRIMARY KEY (provider, external_id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""",
    """CREATE TABLE IF NOT EXISTS bb_login_tickets (
        token_hash VARCHAR(64) PRIMARY KEY,
        provider VARCHAR(32) NOT NULL,
        external_id VARCHAR(191) NOT NULL,
        username_hint VARCHAR(64),
        created_at BIGINT NOT NULL,
        expires_at BIGINT NOT NULL,
        used_at BIGINT
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""",
    """CREATE TABLE IF NOT EXISTS bb_auth_nonces (
        provider VARCHAR(32) NOT NULL,
        nonce_hash VARCHAR(64) NOT NULL,
        seen_at BIGINT NOT NULL,
        PRIMARY KEY (provider, nonce_hash)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""",
    """CREATE TABLE IF NOT EXISTS bb_audit (
        id INT AUTO_INCREMENT PRIMARY KEY,
        ts VARCHAR(32), actor VARCHAR(64), action VARCHAR(64), detail TEXT
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""",
    # MySQL 变体补齐 platform 表（老平台这个表只在 SQLite schema 里，MySQL 下会缺表）。
    """CREATE TABLE IF NOT EXISTS bb_user_platform (
        username VARCHAR(191) PRIMARY KEY,
        platform_user VARCHAR(191),
        platform_pass_enc TEXT,
        note VARCHAR(255),
        updated_at VARCHAR(32)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""",
    """CREATE TABLE IF NOT EXISTS bb_user_llm_fn (
        username VARCHAR(191) NOT NULL,
        purpose VARCHAR(32) NOT NULL,
        provider VARCHAR(64),
        base_url VARCHAR(255),
        model VARCHAR(255),
        temperature DOUBLE,
        max_tokens INT,
        enabled INT NOT NULL DEFAULT 1,
        api_key_enc TEXT,
        updated_at VARCHAR(32),
        PRIMARY KEY (username, purpose)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""",
    """CREATE TABLE IF NOT EXISTS bb_user_llm (
        username VARCHAR(191) PRIMARY KEY,
        provider VARCHAR(64),
        base_url VARCHAR(255),
        model VARCHAR(255),
        temperature DOUBLE,
        max_tokens INT,
        enabled INT NOT NULL DEFAULT 1,
        api_key_enc TEXT,
        updated_at VARCHAR(32)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""",
)


def _now() -> str:
    return time.strftime('%Y-%m-%d %H:%M:%S')


def ensure_ready() -> bool:
    """建表 + 首个管理员引导（幂等；失败返回 False 不抛）。"""
    d = _db()
    if d is None:
        return False
    with _LOCK:
        if _READY[0]:
            return True
        schema = _SCHEMA_MYSQL if d._is_mysql else _SCHEMA_SQLITE
        try:
            for sql in schema:
                d.execute(sql)
        except Exception as e:
            print(f'[user_db] 建表失败: {e}')
            return False
        _READY[0] = True
    try:
        if not list_users():
            _bootstrap_admin()
    except Exception as e:
        print(f'[user_db] 管理员引导失败（可后台手动建）: {e}')
    _STATE['bootstrapped'] = True
    print('[user_db] 用户库就绪：%s' % _STATE.get('detail', ''))
    return True


def status_text() -> str:
    if not _READY[0]:
        ok = ensure_ready()
        if not ok:
            return '用户库: 未就绪（%s）' % (_STATE.get('error') or '连接失败')
    return '用户库: %s' % (_STATE.get('detail') or _STATE.get('engine') or '?')


# ============ 口令哈希 ============
def hash_password(pw: str) -> str:
    salt = secrets.token_hex(8)
    h = hashlib.pbkdf2_hmac('sha256', pw.encode('utf-8'), salt.encode('utf-8'), PBKDF2_ROUNDS)
    return 'pbkdf2_sha256$%d$%s$%s' % (PBKDF2_ROUNDS, salt, h.hex())


def verify_password(pw: str, stored: str) -> bool:
    try:
        algo, rounds, salt, hexhash = (stored or '').split('$', 3)
        if algo != 'pbkdf2_sha256':
            return False
        h = hashlib.pbkdf2_hmac('sha256', pw.encode('utf-8'), salt.encode('utf-8'), int(rounds))
        return hmac.compare_digest(h.hex(), hexhash)
    except Exception:
        return False


def _token_hash(token: str) -> str:
    return hashlib.sha256((token or '').encode('utf-8')).hexdigest()


# ============ 行 <-> 字典 ============
def _row_to_user(row: Optional[dict]) -> Optional[dict]:
    if not row:
        return None
    u = dict(row)
    raw = u.get('perms')
    perms = None
    if isinstance(raw, str) and raw.strip():
        try:
            val = json.loads(raw)
            if isinstance(val, list):
                perms = [str(x) for x in val]
        except Exception:
            perms = None
    u['perms'] = perms
    try:
        u['id'] = int(u.get('id'))
    except Exception:
        pass
    u['status'] = int(u.get('status') or 0)
    return u


def is_shadow(user_or_name) -> bool:
    """是不是「影子用户」（外部 API KEY 在平台内的身份 `ext:<key_id>`）。

    影子用户不是 bb_users 里的人，也不该有平台页面权限（fail-closed）。
    """
    if isinstance(user_or_name, dict):
        u = str(user_or_name.get('username') or '')
    else:
        u = str(user_or_name or '')
    return u.startswith('ext:')


def effective_perms(user: Optional[dict]) -> List[str]:
    """用户实际生效的权限组；admin=全部；未登录=游客权限；影子用户=无（见 is_shadow）。"""
    if is_shadow(user):
        return []          # 影子用户：平台内没有页面权限（最小权限，别 fail-open）
    if not user:
        return list(load_cfg().get('guest_perms') or ALL_PERMS)
    if str(user.get('role') or '') == 'admin':
        return list(ALL_PERMS)
    perms = user.get('perms')
    if perms is None:
        return list(load_cfg().get('default_user_perms') or ALL_PERMS)
    return list(perms)


def can(user: Optional[dict], page_key: str) -> bool:
    """权限判定：admin 全通；未知页面键放行（fail-open，避免新页面被误锁）。

    老平台的「功能卡」查询（core.cards.has_perm）改成可注入钩子：默认没有钩子 =
    没有卡（返回 False），本包不 import 任何 core.*；需要时调用 set_card_hook(fn)。
    影子用户（`ext:<key_id>`）**fail-closed**：平台页面一律不给。
    """
    if is_shadow(user):
        return False
    perms = effective_perms(user)
    if '*' in perms:
        return True
    gk = group_of_page(page_key)
    if gk is None:
        return True
    if gk in perms:
        return True
    return _card_has_perm(str((user or {}).get('username') or ''), gk)


# ---- 功能卡钩子（老平台 core.cards 的可选替代） ----
_CARD_HOOK = None


def set_card_hook(fn) -> None:
    """注入功能卡判定钩子 fn(username, group_key) -> bool；传 None 取消。"""
    global _CARD_HOOK
    _CARD_HOOK = fn


def _card_has_perm(username: str, group_key: str) -> bool:
    fn = _CARD_HOOK
    if fn is None:
        return False
    try:
        return bool(fn(str(username or ''), str(group_key or '')))
    except Exception:
        return False


# ============ 用户 CRUD ============
_USERNAME_OK = set('abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-.@')


def check_username(name: str) -> Tuple[bool, str]:
    name = (name or '').strip()
    if not (3 <= len(name) <= 32):
        return False, '用户名长度需 3~32 个字符'
    if not all((c in _USERNAME_OK) or ('\u4e00' <= c <= '\u9fff') for c in name):
        return False, '用户名只能用字母/数字/下划线/中文'
    return True, ''


def check_password(pw: str) -> Tuple[bool, str]:
    if not pw or len(pw) < 6:
        return False, '密码至少 6 位'
    if len(pw) > 128:
        return False, '密码过长'
    return True, ''


def get_user(username: str) -> Optional[dict]:
    if not ensure_ready():
        return None
    rows = _db().query('SELECT * FROM bb_users WHERE username = ?', (username or '',))
    return _row_to_user(rows[0] if rows else None)


def list_users() -> List[dict]:
    if not ensure_ready():
        return []
    rows = _db().query('SELECT * FROM bb_users ORDER BY id ASC')
    return [_row_to_user(r) for r in rows]


def create_user(username: str, password: str, role: str = 'user',
                perms: Optional[List[str]] = None) -> Tuple[bool, str]:
    ok, msg = check_username(username)
    if not ok:
        return False, msg
    ok, msg = check_password(password)
    if not ok:
        return False, msg
    if not ensure_ready():
        return False, '用户库未就绪'
    if get_user(username):
        return False, '用户名已存在'
    if role not in ('user', 'admin'):
        role = 'user'
    pj = json.dumps(list(perms), ensure_ascii=False) if isinstance(perms, list) else None
    try:
        _db().execute(
            'INSERT INTO bb_users (username, password_hash, role, perms, status, created_at) '
            'VALUES (?, ?, ?, ?, 1, ?)',
            (username.strip(), hash_password(password), role, pj, _now()))
    except Exception as e:
        return False, '写入失败：%s' % e
    return True, ''


def set_password(username: str, password: str) -> Tuple[bool, str]:
    ok, msg = check_password(password)
    if not ok:
        return False, msg
    if not ensure_ready():
        return False, '用户库未就绪'
    if not get_user(username):
        return False, '用户不存在'
    _db().execute('UPDATE bb_users SET password_hash = ? WHERE username = ?',
                  (hash_password(password), username))
    return True, '密码已重置'


def set_role(username: str, role: str) -> Tuple[bool, str]:
    if role not in ('user', 'admin'):
        return False, '角色只能是 user / admin'
    if not ensure_ready():
        return False, '用户库未就绪'
    if not get_user(username):
        return False, '用户不存在'
    _db().execute('UPDATE bb_users SET role = ? WHERE username = ?', (role, username))
    return True, '角色已更新'


def set_perms(username: str, perms: Optional[List[str]]) -> Tuple[bool, str]:
    if not ensure_ready():
        return False, '用户库未就绪'
    if not get_user(username):
        return False, '用户不存在'
    pj = json.dumps(list(perms), ensure_ascii=False) if isinstance(perms, list) else None
    _db().execute('UPDATE bb_users SET perms = ? WHERE username = ?', (pj, username))
    return True, '权限已保存'


def set_status(username: str, status: int) -> Tuple[bool, str]:
    if not ensure_ready():
        return False, '用户库未就绪'
    if not get_user(username):
        return False, '用户不存在'
    _db().execute('UPDATE bb_users SET status = ? WHERE username = ?',
                  (1 if int(status) else 0, username))
    return True, '已启用' if int(status) else '已禁用'


def delete_user(username: str) -> Tuple[bool, str]:
    if not ensure_ready():
        return False, '用户库未就绪'
    u = get_user(username)
    if not u:
        return False, '用户不存在'
    if str(u.get('role')) == 'admin':
        admins = [x for x in list_users() if str(x.get('role')) == 'admin']
        if len(admins) <= 1:
            return False, '至少要留一个管理员'
    _db().execute('DELETE FROM bb_users WHERE username = ?', (username,))
    _db().execute('DELETE FROM bb_sessions WHERE user_id = ?', (u.get('id'),))
    try:
        _db().execute('DELETE FROM bb_user_llm WHERE username = ?', (username,))  # BYO 配置一并清
    except Exception:
        pass
    return True, '已删除'


def ensure_user(username: str, role: str = 'user') -> Tuple[bool, str]:
    """平台 SSO 用户首次出现时入库（无密码占位，后续可后台重置密码）。"""
    username = (username or '').strip()
    ok, msg = check_username(username)
    if not ok:
        return False, msg
    if get_user(username):
        return True, '已存在'
    if not ensure_ready():
        return False, '用户库未就绪'
    try:
        _db().execute(
            'INSERT INTO bb_users (username, password_hash, role, perms, status, created_at) '
            'VALUES (?, ?, ?, NULL, 1, ?)',
            (username, 'platform-sso', role if role in ('user', 'admin') else 'user', _now()))
    except Exception as e:
        return False, '写入失败：%s' % e
    return True, '已建库'


# ============ 会话 ============
def login(username: str, password: str, days: int = SESSION_DAYS) -> Tuple[Optional[str], str]:
    """校验账号密码 → 发会话 token（库里只存 sha256）。返回 (token, 错误信息)。"""
    if not ensure_ready():
        return None, '用户库未就绪'
    u = get_user(username)
    if not u:
        return None, '账号或密码不对'
    if not int(u.get('status') or 0):
        return None, '账号已被禁用，请联系管理员'
    stored = str(u.get('password_hash') or '')
    if stored == 'platform-sso':
        return None, '该账号是平台账号，请从 BB 客户端或平台入口登录'
    if not verify_password(password, stored):
        return None, '账号或密码不对'
    token = secrets.token_urlsafe(32)
    exp = int(time.time()) + days * 86400
    try:
        _db().execute('INSERT INTO bb_sessions (token_hash, user_id, created_at, expires_at) VALUES (?, ?, ?, ?)',
                      (_token_hash(token), u.get('id'), _now(), exp))
        _db().execute('UPDATE bb_users SET last_login = ? WHERE id = ?', (_now(), u.get('id')))
    except Exception as e:
        return None, '会话写入失败：%s' % e
    return token, ''


def mint_session(username: str, days: int = SESSION_DAYS) -> Tuple[Optional[str], str]:
    """免密发会话：给**已通过外部认证**（平台 SSO / 平台账号代理）的用户发本地会话。

    调用方必须先完成平台侧身份校验（ensure_user 已入库），这里只负责落本地会话。
    """
    if not ensure_ready():
        return None, '用户库未就绪'
    u = get_user(username)
    if not u:
        return None, '用户不存在'
    if not int(u.get('status') or 0):
        return None, '账号已被禁用，请联系管理员'
    token = secrets.token_urlsafe(32)
    exp = int(time.time()) + days * 86400
    try:
        _db().execute('INSERT INTO bb_sessions (token_hash, user_id, created_at, expires_at) VALUES (?, ?, ?, ?)',
                      (_token_hash(token), u.get('id'), _now(), exp))
        _db().execute('UPDATE bb_users SET last_login = ? WHERE id = ?', (_now(), u.get('id')))
    except Exception as e:
        return None, '会话写入失败：%s' % e
    return token, ''


def logout(token: str) -> None:
    if not token or not ensure_ready():
        return
    try:
        _db().execute('DELETE FROM bb_sessions WHERE token_hash = ?', (_token_hash(token),))
    except Exception:
        pass


def resolve_session(token: str) -> Optional[dict]:
    """cookie 里的 token → 用户字典；无效/过期/被禁用返回 None。"""
    if not token or not ensure_ready():
        return None
    try:
        rows = _db().query('SELECT * FROM bb_sessions WHERE token_hash = ?', (_token_hash(token),))
    except Exception:
        return None
    if not rows:
        return None
    row = rows[0]
    try:
        if int(row.get('expires_at') or 0) < int(time.time()):
            return None
    except Exception:
        return None
    rows2 = _db().query('SELECT * FROM bb_users WHERE id = ?', (row.get('user_id'),))
    u = _row_to_user(rows2[0] if rows2 else None)
    if not u or not int(u.get('status') or 0):
        return None
    return u


def purge_expired_sessions() -> int:
    if not ensure_ready():
        return 0
    try:
        return int(_db().execute('DELETE FROM bb_sessions WHERE expires_at < ?', (int(time.time()),)))
    except Exception:
        return 0


# ============ 审计 ============
def audit(actor: str, action: str, detail: str = '') -> None:
    if not ensure_ready():
        return
    try:
        _db().execute('INSERT INTO bb_audit (ts, actor, action, detail) VALUES (?, ?, ?, ?)',
                      (_now(), str(actor or '')[:64], str(action or '')[:64], str(detail or '')[:500]))
    except Exception:
        pass


# ============ 用户自带模型（BYO LLM） ============
# 每用户一行配置；api_key 走 secret_box 加密落库，运行时由上层顶到平台默认之上。


def _sb():
    """本包内的 secret_box 模块（恒定存在）。"""
    return _secret_box


def get_user_platform(username: str) -> dict:
    """读某用户绑的平台账号（密码解密；没有 → {}）。"""
    if not username or not ensure_ready():
        return {}
    try:
        rows = _db().query('SELECT * FROM bb_user_platform WHERE username = ?', (username,))
    except Exception:
        return {}
    if not rows:
        return {}
    r = rows[0]
    pw = r.get('platform_pass_enc') or ''
    if pw:
        try:
            pw = _sb().decrypt(pw)
        except Exception:
            pw = ''
    return {'platform_user': r.get('platform_user') or '', 'platform_pass': pw,
            'note': r.get('note') or '', 'updated_at': r.get('updated_at') or ''}


def set_user_platform(username: str, platform_user: str, platform_pass: str, note: str = '') -> bool:
    """绑/改某用户的平台账号（密码走 secret_box 加密落库）。"""
    if not username or not ensure_ready():
        return False
    pu = (platform_user or '').strip()
    if not pu:
        return clear_user_platform(username)
    pw = (platform_pass or '').strip()
    try:
        if pw and not _sb().is_encrypted(pw):
            pw = _sb().encrypt(pw)
    except Exception:
        return False
    try:
        _db().execute('DELETE FROM bb_user_platform WHERE username = ?', (username,))
        _db().execute('INSERT INTO bb_user_platform (username, platform_user, platform_pass_enc,'
                      ' note, updated_at) VALUES (?, ?, ?, ?, ?)',
                      (username, pu, pw, (note or '')[:255], _now()))
        return True
    except Exception as e:
        print('[user_db] 绑平台账号失败: %s' % e)
        return False


def clear_user_platform(username: str) -> bool:
    """解绑（回落共享账号）。"""
    if not username or not ensure_ready():
        return False
    try:
        _db().execute('DELETE FROM bb_user_platform WHERE username = ?', (username,))
        return True
    except Exception:
        return False


def all_user_platform() -> List[dict]:
    """全部绑定（管理页显示用；不回显密码，只给长度）。"""
    if not ensure_ready():
        return []
    try:
        rows = _db().query('SELECT username, platform_user, note, updated_at FROM bb_user_platform')
    except Exception:
        return []
    return [dict(r) for r in (rows or [])]


def get_user_llm_fn(username: str, purpose: str = '') -> Optional[dict]:
    """读某用户某用途的自带模型；无则回落到默认（purpose='all' → 旧表）。"""
    if not username:
        return None
    if not ensure_ready():
        return None
    p = (purpose or '').strip() or 'all'
    for probe in ([p] if p == 'all' else [p, 'all']):
        try:
            rows = _db().query('SELECT * FROM bb_user_llm_fn WHERE username = ? AND purpose = ?',
                               (username, probe))
        except Exception:
            rows = []
        if rows:
            r = rows[0]
            key = r.get('api_key_enc') or ''
            if key:
                try:
                    key = _sb().decrypt(key)
                except Exception:
                    key = ''
            return {'provider': r.get('provider') or '', 'base_url': r.get('base_url') or '',
                    'model': r.get('model') or '', 'temperature': r.get('temperature'),
                    'max_tokens': r.get('max_tokens'), 'enabled': int(r.get('enabled') or 0),
                    'api_key': key, 'purpose': probe}
    # 回落链最后一步：旧表 bb_user_llm（每用户一行，等于历史默认行）
    if p != 'all':
        return get_user_llm(username)
    return None


def set_user_llm_fn(username: str, purpose: str, cfg: dict) -> bool:
    """写某用户某用途的自带模型（api_key 走 secret_box 加密）。"""
    if not username or not ensure_ready():
        return False
    p = (purpose or '').strip() or 'all'
    key = (cfg.get('api_key') or '').strip()
    if key:
        try:
            if not _sb().is_encrypted(key):
                key = _sb().encrypt(key)
        except Exception:
            return False
    d = _db()
    try:
        d.execute('DELETE FROM bb_user_llm_fn WHERE username = ? AND purpose = ?', (username, p))
        d.execute('INSERT INTO bb_user_llm_fn (username, purpose, provider, base_url, model,'
                  ' temperature, max_tokens, enabled, api_key_enc, updated_at)'
                  ' VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                  (username, p, cfg.get('provider') or '', cfg.get('base_url') or '',
                   cfg.get('model') or '', cfg.get('temperature'), cfg.get('max_tokens'),
                   1 if cfg.get('enabled', True) else 0, key, _now()))
        return True
    except Exception as e:
        print('[user_db] 写按用途模型失败: %s' % e)
        return False


def clear_user_llm_fn(username: str, purpose: str) -> bool:
    """清掉某用途（回落默认）。"""
    if not username or not ensure_ready():
        return False
    try:
        _db().execute('DELETE FROM bb_user_llm_fn WHERE username = ? AND purpose = ?',
                      (username, (purpose or '').strip() or 'all'))
        return True
    except Exception:
        return False


def get_user_llm(username: str) -> Optional[dict]:
    """读用户自己的模型配置；没配过返回 None。

    返回里的 api_key 是**解密后的明文**——只给服务端发请求用，
    任何 UI/日志/接口都不得再把它传出去（回显红线）。
    """
    u = str(username or '').strip()
    if not u:
        return None
    try:
        rows = _db().query('SELECT * FROM bb_user_llm WHERE username = ?', (u,))
    except Exception:
        return None
    if not rows:
        return None
    r = dict(rows[0])
    r['api_key'] = _sb().decrypt(r.pop('api_key_enc', '') or '')
    r['enabled'] = bool(int(r.get('enabled') or 0))
    return r


def user_llm_active(username: str) -> bool:
    """该用户是否启用了自带模型（启用 + base_url/model/key 齐；缺 key 视为没配好）。"""
    c = get_user_llm(username)
    if not c or not c.get('enabled'):
        return False
    return bool((c.get('base_url') or '').strip() and (c.get('model') or '').strip()
                and (c.get('api_key') or '').strip())


def save_user_llm(username: str, cfg: Optional[dict] = None,
                  key_plain: Optional[str] = None, clear_key: bool = False) -> Tuple[bool, str]:
    """保存用户自带模型配置。

    key_plain：None=保留已存的 key；''（或 clear_key=True）=清除；非空=存新值（加密落库）。
    cfg 里的 base_url/model/temperature/max_tokens/enabled 谁传了改谁。
    """
    u = str(username or '').strip()
    if not u:
        return False, '未登录'
    if not ensure_ready():
        return False, '用户库未就绪'
    cfg = cfg or {}
    old = get_user_llm(u) or {}
    if clear_key or key_plain == '':
        enc = ''
    elif key_plain is None:
        enc = _sb().encrypt((old.get('api_key') or '')) if old.get('api_key') else ''
    else:
        enc = _sb().encrypt(str(key_plain).strip())
    enabled = int(bool(cfg['enabled'])) if 'enabled' in cfg else int(bool(old.get('enabled', True)))
    try:
        _db().execute(
            'REPLACE INTO bb_user_llm (username, provider, base_url, model, temperature, '
            'max_tokens, enabled, api_key_enc, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
            (u,
             str(cfg.get('provider') or old.get('provider') or '自定义')[:64],
             str(cfg.get('base_url') if 'base_url' in cfg else (old.get('base_url') or '')).strip()[:255],
             str(cfg.get('model') if 'model' in cfg else (old.get('model') or '')).strip()[:255],
             float(cfg['temperature']) if cfg.get('temperature') is not None else (float(old['temperature']) if old.get('temperature') is not None else None),
             int(cfg['max_tokens']) if cfg.get('max_tokens') else (int(old['max_tokens']) if old.get('max_tokens') else None),
             enabled, enc, _now()))
    except Exception as e:
        return False, '写入失败：%s' % e
    audit(u, 'save-user-llm', 'enabled=%s' % bool(enabled))
    return True, ''


def clear_user_llm(username: str) -> Tuple[bool, str]:
    """整行删除（用户想彻底回到平台默认）。"""
    u = str(username or '').strip()
    if not u:
        return False, '未登录'
    try:
        _db().execute('DELETE FROM bb_user_llm WHERE username = ?', (u,))
    except Exception as e:
        return False, '删除失败：%s' % e
    audit(u, 'clear-user-llm', '')
    return True, ''


def list_audit(limit: int = 50) -> List[dict]:
    if not ensure_ready():
        return []
    try:
        return _db().query('SELECT * FROM bb_audit ORDER BY id DESC LIMIT %d' % max(1, min(500, int(limit))))
    except Exception:
        return []


# ============ 外部身份映射（手机 / 微信 / BOT / SSO） ============
IDENTITY_PROVIDERS = ('phone', 'wechat', 'bot', 'sso')
_PROVIDER_PREFIX = {'phone': 'ph', 'wechat': 'wx', 'bot': 'bot', 'sso': 'sso'}


def _id_provider(value: Any) -> str:
    p = str(value or '').strip().lower()
    return p if p in IDENTITY_PROVIDERS else ''


def link_identity(provider: str, external_id: str, username: str,
                  note: str = '') -> Tuple[bool, str]:
    """把一个外部身份绑定到 V6 用户；同一 provider+external_id 唯一。"""
    p = _id_provider(provider)
    ext = str(external_id or '').strip()
    u = str(username or '').strip()
    if not p:
        return False, 'provider 只能是 phone/wechat/bot/sso'
    if not ext:
        return False, 'external_id 不能为空'
    if not ensure_ready():
        return False, '用户库未就绪'
    if not get_user(u):
        return False, 'V6 用户不存在'
    d = _db()
    now = _now()
    try:
        if getattr(d, '_is_mysql', False):
            d.execute(
                'REPLACE INTO bb_identities '
                '(provider, external_id, username, status, note, created_at, updated_at) '
                'VALUES (?, ?, ?, 1, ?, ?, ?)',
                (p, ext, u, str(note or '')[:255], now, now))
        else:
            d.execute(
                'INSERT OR REPLACE INTO bb_identities '
                '(provider, external_id, username, status, note, created_at, updated_at) '
                'VALUES (?, ?, ?, 1, ?, ?, ?)',
                (p, ext, u, str(note or '')[:255], now, now))
        audit(u, 'identity-link', '%s:%s' % (p, ext))
        return True, '已绑定'
    except Exception as e:
        return False, '绑定失败：%s' % e


def unlink_identity(provider: str, external_id: str) -> Tuple[bool, str]:
    p = _id_provider(provider)
    ext = str(external_id or '').strip()
    if not (p and ext):
        return False, '参数不完整'
    if not ensure_ready():
        return False, '用户库未就绪'
    try:
        _db().execute('DELETE FROM bb_identities WHERE provider = ? AND external_id = ?',
                      (p, ext))
        return True, '已解绑'
    except Exception as e:
        return False, '解绑失败：%s' % e


def list_identities(limit: int = 200) -> List[dict]:
    if not ensure_ready():
        return []
    try:
        return _db().query(
            'SELECT i.provider, i.external_id, i.username, i.status, i.note, '
            'i.created_at, i.updated_at, u.role, u.status AS user_status '
            'FROM bb_identities i LEFT JOIN bb_users u ON u.username = i.username '
            'ORDER BY i.updated_at DESC LIMIT %d'
            % max(1, min(500, int(limit))))
    except Exception:
        return []


def create_login_ticket(provider: str, external_id: str, nonce: str,
                        username_hint: str = '', ttl: int = 120
                        ) -> Tuple[Optional[str], str]:
    """可信来源（BOT/短信/微信桥）签名通过后，发一次性登录票据。

    票据只返回一次；库里存 hash。nonce 做重放保护。
    """
    p = _id_provider(provider)
    ext = str(external_id or '').strip()
    non = str(nonce or '').strip()
    if not (p and ext and non):
        return None, '参数不完整'
    if len(non) < 8 or len(non) > 64:
        return None, 'nonce 长度不合法'
    if not ensure_ready():
        return None, '用户库未就绪'
    now = int(time.time())
    ttl = max(30, min(300, int(ttl or 120)))
    token = secrets.token_urlsafe(32)
    d = _db()
    nonce_hash = hashlib.sha256(('%s|%s' % (p, non)).encode('utf-8')).hexdigest()
    try:
        d.execute('DELETE FROM bb_auth_nonces WHERE seen_at < ?', (now - 86400,))
        d.execute('DELETE FROM bb_login_tickets WHERE expires_at < ?',
                  (now - 86400,))
    except Exception:
        pass
    try:
        d.execute(
            'INSERT INTO bb_auth_nonces (provider, nonce_hash, seen_at) '
            'VALUES (?, ?, ?)', (p, nonce_hash, now))
    except Exception:
        return None, '请求重复（nonce 已用过）'
    try:
        d.execute(
            'INSERT INTO bb_login_tickets '
            '(token_hash, provider, external_id, username_hint, created_at, '
            ' expires_at, used_at) VALUES (?, ?, ?, ?, ?, ?, NULL)',
            (_token_hash(token), p, ext, str(username_hint or '')[:64],
             now, now + ttl))
    except Exception as e:
        return None, '票据写入失败：%s' % e
    return token, ''


def redeem_login_ticket(ticket: str) -> Dict[str, Any]:
    """一次性票据 → 外部身份；过期/已用/不存在都失败。"""
    t = str(ticket or '').strip()
    if not t:
        return {'ok': False, 'message': '票据为空'}
    if not ensure_ready():
        return {'ok': False, 'message': '用户库未就绪'}
    d = _db()
    try:
        rows = d.query(
            'SELECT * FROM bb_login_tickets WHERE token_hash = ?',
            (_token_hash(t),))
    except Exception as e:
        return {'ok': False, 'message': '票据读取失败：%s' % e}
    if not rows:
        return {'ok': False, 'message': '票据无效'}
    row = rows[0]
    now = int(time.time())
    if row.get('used_at'):
        return {'ok': False, 'message': '票据已使用'}
    if int(row.get('expires_at') or 0) < now:
        return {'ok': False, 'message': '票据已过期'}
    try:
        d.execute(
            'UPDATE bb_login_tickets SET used_at = ? '
            'WHERE token_hash = ? AND used_at IS NULL',
            (now, _token_hash(t)))
    except Exception as e:
        return {'ok': False, 'message': '票据核销失败：%s' % e}
    return {
        'ok': True,
        'provider': str(row.get('provider') or ''),
        'external_id': str(row.get('external_id') or ''),
        'username_hint': str(row.get('username_hint') or ''),
    }


def resolve_identity(provider: str, external_id: str, create: bool = True,
                     username_hint: str = '',
                     allow_existing_hint: bool = False) -> Dict[str, Any]:
    """登录侧入口：外部身份 → V6 用户名；无映射时可自动建 platform-sso 用户。

    allow_existing_hint 默认 False：登录侧不能凭外部传入的用户名直接绑定已有账号
    （含 admin），避免可信来源被攻破后接管任意账号。后台人工绑定/建号才传 True。
    """
    p = _id_provider(provider)
    ext = str(external_id or '').strip()
    if not (p and ext):
        return {'ok': False, 'message': '身份参数不完整'}
    if not ensure_ready():
        return {'ok': False, 'message': '用户库未就绪'}
    rows = _db().query(
        'SELECT username FROM bb_identities WHERE provider = ? AND external_id = ?',
        (p, ext))
    if rows:
        username = str(rows[0].get('username') or '')
        u = get_user(username)
        if not u:
            return {'ok': False, 'message': '映射用户不存在'}
        if not int(u.get('status') or 0):
            return {'ok': False, 'message': '账号已禁用'}
        return {'ok': True, 'username': username, 'created': False}
    if not create:
        return {'ok': False, 'message': '身份未绑定'}
    base = _PROVIDER_PREFIX.get(p, p)
    digest = hashlib.sha256(ext.encode('utf-8')).hexdigest()[:10]
    username = str(username_hint or '').strip()
    if username and get_user(username) and not allow_existing_hint:
        username = ''
    if not username:
        username = '%s_%s' % (base, digest)
    ok, msg = ensure_user(username)
    if not ok:
        for i in range(2, 10):
            alt = '%s_%s_%d' % (base, digest, i)
            ok, msg = ensure_user(alt)
            if ok:
                username = alt
                break
    if not ok:
        return {'ok': False, 'message': '自动建用户失败：%s' % msg}
    ok, msg = link_identity(p, ext, username, note='auto')
    if not ok:
        return {'ok': False, 'message': msg}
    return {'ok': True, 'username': username, 'created': True}


# ============ 管理员引导 ============
def _bootstrap_admin() -> None:
    cfg = load_cfg()
    pw = str(cfg.get('admin_password') or '').strip()
    generated = False
    if not pw:
        pw = secrets.token_urlsafe(9)
        generated = True
    ok, msg = create_user('admin', pw, role='admin')
    if not ok:
        print(f'[user_db] 初始管理员创建失败: {msg}')
        return
    print('=' * 56)
    print('[user_db] 已创建初始管理员账号（请登录后台管理后尽快改密码）')
    print('          用户名: admin')
    print('          密  码: %s' % pw)
    print('=' * 56)
    if generated:
        path = admin_bootstrap_path()
        try:
            os.makedirs(os.path.dirname(path) or '.', exist_ok=True)
            with open(path, 'w', encoding='utf-8') as f:
                f.write('BIGBUT 平台初始管理员\n用户名: admin\n密码: %s\n'
                        '（首次登录后请在「后台管理 → 重置密码」里改掉，并删除本文件）\n' % pw)
            print('[user_db] 密码已另存一份: %s' % path)
        except Exception:
            pass
