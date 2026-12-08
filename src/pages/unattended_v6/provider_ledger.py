# -*- coding: utf-8 -*-
"""[1114 V6] 任务账本（P-2）。

向 ``<data_root>/provider_tasks.jsonl`` 追加写生成任务记录，一行一条 JSON。

字段约定（缺失字段不补、不报错；调用方给什么写什么）：
- ts：ISO 时间，调用方未提供时由本模块生成；
- project / segment / provider / attempt / key_hash / outcome / error_code /
  latency_ms：原样写入；
- est_cost：默认 None（=只计次），调用方未提供时写 null。

约束：
- 线程安全：模块级锁串行化追加；
- 账本写失败只返回 False，不抛异常（主流程不能被账本挂掉）；
- read_provider_tasks(root=None) 读回解析后的列表（坏行跳过），供测试与对账。

data root 解析与 feature_flags.py 同一套：显式 root 参数 > 环境变量
BB_DATA_ROOT > 仓库内 data/。
"""
from __future__ import annotations

import json
import os
import threading
from datetime import datetime
from typing import Any, Dict, List

LEDGER_FILENAME = 'provider_tasks.jsonl'

# 账本字段名（仅供对账/文档参考；写入时不做校验、不补齐）
FIELD_NAMES = ('ts', 'project', 'segment', 'provider', 'attempt',
               'key_hash', 'outcome', 'error_code', 'latency_ms', 'est_cost')

_LOCK = threading.Lock()


def data_root(root: Any = None) -> str:
    """数据根目录：显式 root 参数 > 环境变量 BB_DATA_ROOT > 仓库内 bigbut/v6/data。"""
    if root is not None and str(root).strip():
        return os.path.abspath(os.path.expanduser(str(root)))
    env = os.environ.get('BB_DATA_ROOT')
    if env and env.strip():
        return os.path.abspath(os.path.expanduser(env.strip()))
    return os.path.abspath(os.path.join(
        os.path.dirname(__file__), '..', '..', '..', 'v6', 'data'))


def ledger_path(root: Any = None) -> str:
    """provider_tasks.jsonl 的绝对路径（直接落在数据根目录下）。"""
    return os.path.join(data_root(root), LEDGER_FILENAME)


def _now_iso() -> str:
    return datetime.now().isoformat(timespec='seconds')


def append_provider_task(root: Any = None, **fields: Any) -> bool:
    """追加一条任务记录；成功 True，任何写失败返回 False（不抛异常）。

    - ts 未提供时自动生成 ISO 时间；est_cost 未提供时写 null（只计次）；
    - 其余字段缺失不补，不做类型转换；
    - root 参数仅供测试注入数据根目录；生产调用不传即可。
    """
    record: Dict[str, Any] = {}
    for key, value in fields.items():
        record[str(key)] = value
    if 'ts' not in record:
        record['ts'] = _now_iso()
    if 'est_cost' not in record:
        record['est_cost'] = None
    try:
        line = json.dumps(record, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return False
    path = ledger_path(root)
    try:
        with _LOCK:
            directory = os.path.dirname(path)
            if directory:
                os.makedirs(directory, exist_ok=True)
            with open(path, 'a', encoding='utf-8', newline='\n') as f:
                f.write(line + '\n')
        return True
    except (OSError, ValueError):
        return False


def read_provider_tasks(root: Any = None) -> List[Dict[str, Any]]:
    """读回账本记录；文件缺失或单行损坏时跳过，返回解析后的 dict 列表。"""
    path = ledger_path(root)
    rows: List[Dict[str, Any]] = []
    try:
        with open(path, encoding='utf-8') as f:
            for line in f:
                text = line.strip()
                if not text:
                    continue
                try:
                    row = json.loads(text)
                except ValueError:
                    continue
                if isinstance(row, dict):
                    rows.append(row)
    except OSError:
        return []
    return rows
