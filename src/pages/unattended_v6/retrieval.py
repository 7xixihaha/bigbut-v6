# -*- coding: utf-8 -*-
"""[1024 V6] 长文本检索：切块 + 中文 bigram BM25 + 按集过滤。

纯逻辑，不依赖 NiceGUI / GPU / 网络；不修改入参。
P0 先用 BM25，P2 可替换/叠加 embedding。
"""
from __future__ import annotations

import copy
import hashlib
import math
import re
from collections import Counter, OrderedDict
from typing import Any, Dict, Iterable, List, Optional

VERSION = 'v6-retrieval-2'
_CJK = re.compile(r'[\u4e00-\u9fff]+')
_ASCII = re.compile(r'[a-z0-9_]+')
_SENTENCE = re.compile(r'(?<=[。！？!?；;])')


def _s(value: Any) -> str:
    return '' if value is None else str(value).strip()


def _as_list(value: Any) -> List[Any]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value]


def chunk_text(
    text: Any,
    max_chars: int = 1000,
    overlap: int = 120,
    episode_no: int = 0,
    prefix: str = 'E00',
    chapter: str = '',
) -> List[Dict[str, Any]]:
    """按段落/句子切块；返回 [{id,episode_no,chapter,text,start,end}]。"""
    raw = _s(text)
    if not raw:
        return []
    max_chars = max(200, int(max_chars or 1000))
    overlap = max(0, min(int(overlap or 0), max_chars // 3))
    paragraphs = [p.strip() for p in re.split(r'\n\s*\n', raw) if p.strip()]
    if not paragraphs:
        paragraphs = [raw]
    pieces: List[str] = []
    for para in paragraphs:
        if len(para) <= max_chars:
            pieces.append(para)
            continue
        # 超长段落先按句号切，再按窗口切
        sentences = [x for x in _SENTENCE.split(para) if x]
        buf = ''
        for sentence in sentences:
            if len(sentence) > max_chars:
                if buf:
                    pieces.append(buf)
                    buf = ''
                for i in range(0, len(sentence), max_chars):
                    pieces.append(sentence[i:i + max_chars])
            elif len(buf) + len(sentence) > max_chars:
                pieces.append(buf)
                buf = sentence
            else:
                buf += sentence
        if buf:
            pieces.append(buf)

    out: List[Dict[str, Any]] = []
    cursor = 0
    prev_tail = ''
    for index, piece in enumerate(pieces, 1):
        body = (prev_tail + piece).strip() if prev_tail else piece
        start = raw.find(piece, cursor)
        if start < 0:
            start = cursor
        end = start + len(piece)
        cursor = end
        out.append({
            'id': '%s-C%02d' % (prefix, index),
            'episode_no': int(episode_no or 0),
            'chapter': _s(chapter),
            'text': body,
            'start': start,
            'end': end,
        })
        prev_tail = piece[-overlap:] if overlap else ''
    return out


def tokenize(text: Any) -> List[str]:
    """中文 bigram + ASCII 词；足够支撑 P0 的 BM25。"""
    raw = _s(text).lower()
    if not raw:
        return []
    tokens: List[str] = []
    for word in _ASCII.findall(raw):
        if len(word) > 1 or word.isdigit():
            tokens.append(word)
    for run in _CJK.findall(raw):
        if len(run) == 1:
            tokens.append(run)
        else:
            tokens.extend(run[i:i + 2] for i in range(len(run) - 1))
    return tokens


class BM25Index:
    """极简 BM25；文档过滤在打分前完成。"""

    def __init__(self, documents: Optional[Iterable[Dict[str, Any]]] = None,
                 k1: float = 1.5, b: float = 0.75):
        self.k1 = float(k1)
        self.b = float(b)
        self.documents: List[Dict[str, Any]] = []
        self._terms: List[Counter] = []
        self._lengths: List[int] = []
        self._df: Counter = Counter()
        self._avgdl = 0.0
        if documents:
            self.add_many(documents)

    def add(self, document: Dict[str, Any]) -> None:
        if not isinstance(document, dict):
            return
        text = _s(document.get('text'))
        if not text:
            return
        doc = copy.deepcopy(document)
        doc['text'] = text
        doc.setdefault('id', 'D%04d' % (len(self.documents) + 1))
        doc.setdefault('episode_no', 0)
        terms = Counter(tokenize(text))
        self.documents.append(doc)
        self._terms.append(terms)
        self._lengths.append(max(1, sum(terms.values())))
        for term in terms:
            self._df[term] += 1
        self._avgdl = sum(self._lengths) / max(1, len(self._lengths))

    def add_many(self, documents: Iterable[Dict[str, Any]]) -> None:
        for document in documents or []:
            self.add(document)

    def _allowed(self, doc: Dict[str, Any], max_episode: Optional[int],
                 min_episode: Optional[int],
                 metadata_filter: Optional[Dict[str, Any]]) -> bool:
        try:
            ep = int(doc.get('episode_no') or 0)
        except (TypeError, ValueError):
            ep = 0
        if max_episode is not None and ep > int(max_episode):
            return False
        if min_episode is not None and ep < int(min_episode):
            return False
        if metadata_filter:
            meta = doc.get('metadata') if isinstance(doc.get('metadata'), dict) else {}
            for key, value in metadata_filter.items():
                if meta.get(key) != value:
                    return False
        return True

    def search(
        self,
        query: Any,
        top_k: int = 8,
        max_episode: Optional[int] = None,
        min_episode: Optional[int] = None,
        metadata_filter: Optional[Dict[str, Any]] = None,
    ) -> List[Dict[str, Any]]:
        terms = tokenize(query)
        if not terms or not self.documents:
            return []
        n = len(self.documents)
        scored: List[Dict[str, Any]] = []
        for doc, tf, length in zip(self.documents, self._terms, self._lengths):
            if not self._allowed(doc, max_episode, min_episode, metadata_filter):
                continue
            score = 0.0
            for term in terms:
                freq = tf.get(term, 0)
                if not freq:
                    continue
                df = self._df.get(term, 0)
                idf = math.log(1.0 + (n - df + 0.5) / (df + 0.5))
                denom = freq + self.k1 * (
                    1.0 - self.b + self.b * length / max(1.0, self._avgdl))
                score += idf * freq * (self.k1 + 1.0) / denom
            if score > 0:
                item = copy.deepcopy(doc)
                item['score'] = round(score, 4)
                scored.append(item)
        scored.sort(key=lambda x: (-x.get('score', 0), int(x.get('episode_no') or 0),
                                   _s(x.get('id'))))
        return scored[:max(0, int(top_k or 0))]


_INDEX_CACHE: 'OrderedDict[str, BM25Index]' = OrderedDict()
_INDEX_CACHE_MAX = 4


def _memory_signature(memory: Any) -> str:
    """稳定签名：只覆盖 chunk id + 文本长度 + 文本，不把全文拼进 key。"""
    chunks = [c for c in _as_list((memory or {}).get('chunks')) if isinstance(c, dict)]
    h = hashlib.sha1()
    for chunk in chunks:
        h.update(_s(chunk.get('id')).encode('utf-8'))
        h.update(b'\0')
        text = _s(chunk.get('text'))
        h.update(str(len(text)).encode('ascii'))
        h.update(b'\0')
        h.update(text.encode('utf-8', 'replace'))
        h.update(b'\0')
    return h.hexdigest()


def get_index(memory: Any) -> BM25Index:
    """按 memory 内容签名缓存 BM25Index；最多保留 4 份，避免 1M 字每次重建。"""
    chunks = [c for c in _as_list((memory or {}).get('chunks')) if isinstance(c, dict)]
    key = _memory_signature(memory)
    index = _INDEX_CACHE.get(key)
    if index is None:
        index = BM25Index(chunks)
        _INDEX_CACHE[key] = index
        while len(_INDEX_CACHE) > _INDEX_CACHE_MAX:
            _INDEX_CACHE.popitem(last=False)
    else:
        _INDEX_CACHE.move_to_end(key)
    return index


def retrieve(
    memory: Any,
    query: Any,
    episode_no: int,
    top_k: int = 8,
    include_global: bool = False,
    index: Optional[BM25Index] = None,
) -> List[Dict[str, Any]]:
    """从 memory.chunks 检索；默认只允许 1..当前集，防未来集泄露。

    index 可注入（测试/批处理）；缺省按 memory 内容签名复用缓存索引。
    """
    if not isinstance(memory, dict):
        return []
    chunks = [c for c in _as_list(memory.get('chunks')) if isinstance(c, dict)]
    if not chunks:
        return []
    index = index or get_index(memory)
    try:
        current = int(episode_no or 0)
    except (TypeError, ValueError):
        current = 0
    results = index.search(query, top_k=top_k, max_episode=current,
                           min_episode=0 if include_global else 1)
    return results


__all__ = ['VERSION', 'chunk_text', 'tokenize', 'BM25Index',
           'get_index', 'retrieve']
