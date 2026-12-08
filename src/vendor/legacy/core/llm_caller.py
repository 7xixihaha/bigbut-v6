#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
大模型调用工具类

提供统一的大模型调用接口，支持多种提供商（OpenAI、DeepSeek、智谱AI等），
支持文本和视觉模型，支持流式和非流式调用。
"""

import json
import asyncio
import os
from pathlib import Path
from typing import Optional, Union, AsyncGenerator, Dict, Any, List
from enum import Enum

import httpx

# [0921 补46 凭据保护] 配置读走助手：api_key 密文自动解密（历史明文原样）
from utils.config_secrets import read_json

# 配置文件路径
CONFIG_DIR = Path(__file__).parent.parent / 'config'
CONFIG_FILE = CONFIG_DIR / 'api_config.json'
RH_CONFIG_FILE = CONFIG_DIR / 'rh_config.json'
PRIORITY_FILE = CONFIG_DIR / 'llm_priority.json'   # [0916 LLM故障顺延] 用户排序/启停


def _config_file() -> Path:
    """V6 等宿主可用 BB_LLM_CONFIG 指向自己的配置；未设则用平台默认卡。"""
    env = str(os.environ.get('BB_LLM_CONFIG') or '').strip()
    return Path(env) if env else CONFIG_FILE


def _is_rh_official_base(base_url: str) -> bool:
    """判断一张卡的 base_url 是否属于 RunningHub 官方端点（空=老卡，按官方处理）。

    [1019 根治] provider 字段只是历史标签：用户完全可以把外部中转站（如
    api.example.com / api.deepseek.com）的卡标成 RunningHub。那种卡必须按
    OpenAI 兼容直连，绝不能被 _overlay_rh_config 用官方地址/空 Key 覆盖掉。
    """
    b = (base_url or '').strip().lower()
    if not b:
        return True
    return 'runninghub.ai' in b or 'runninghub.cn' in b

# 源健康表：key -> 最近失败时间戳；失败源冷却期内直接跳过（自动换源不反复撞死源）
_LLM_HEALTH: Dict[str, float] = {}
_LLM_HEALTH_TTL = 180.0


def _load_priority() -> list:
    """读 llm_priority.json（[{'key','enabled'}...]）；文件不存在=默认顺序。"""
    try:
        if PRIORITY_FILE.exists():
            with open(PRIORITY_FILE, 'r', encoding='utf-8') as f:
                return (json.load(f) or {}).get('order') or []
    except Exception as ex:
        print('[LLMFailover] 读优先级失败(用默认顺序):', ex, flush=True)
    return []


def _source_down(key: str) -> bool:
    import time as _t
    ts = _LLM_HEALTH.get(key or 'primary')
    return bool(ts and (_t.time() - ts) < _LLM_HEALTH_TTL)


def _mark_source_down(key: str, err: str = ''):
    import time as _t
    _LLM_HEALTH[key or 'primary'] = _t.time()
    print('[LLMFailover] 源 %s 进入 %ds 冷却（%s）' % (key or 'primary', int(_LLM_HEALTH_TTL), str(err)[:80]), flush=True)


def _mark_source_up(key: str):
    _LLM_HEALTH.pop(key or 'primary', None)
PRIORITY_FILE = CONFIG_DIR / 'llm_priority.json'   # [0916 LLM故障顺延] 用户排序/启停

# 源健康表：key -> 最近失败时间戳；失败源冷却期内直接跳过（自动换源不反复撞死源）
_LLM_HEALTH: Dict[str, float] = {}
_LLM_HEALTH_TTL = 180.0


def _load_priority() -> list:
    """读 llm_priority.json（[{'key','enabled'}...]）；文件不存在=默认顺序。"""
    try:
        if PRIORITY_FILE.exists():
            with open(PRIORITY_FILE, 'r', encoding='utf-8') as f:
                return (json.load(f) or {}).get('order') or []
    except Exception as ex:
        print('[LLMFailover] 读优先级失败(用默认顺序):', ex, flush=True)
    return []


def _source_down(key: str) -> bool:
    import time as _t
    ts = _LLM_HEALTH.get(key or 'primary')
    return bool(ts and (_t.time() - ts) < _LLM_HEALTH_TTL)


def _mark_source_down(key: str, err: str = ''):
    import time as _t
    _LLM_HEALTH[key or 'primary'] = _t.time()
    print('[LLMFailover] 源 %s 进入 %ds 冷却（%s）' % (key or 'primary', int(_LLM_HEALTH_TTL), str(err)[:80]), flush=True)


def _mark_source_up(key: str):
    _LLM_HEALTH.pop(key or 'primary', None)


class ModelType(Enum):
    """模型类型枚举"""
    TEXT = 'text'
    VISION = 'vision'


class LLMProvider(Enum):
    OPENAI = 'OpenAI'
    DEEPSEEK = 'DeepSeek'
    ZHIPU = '智谱AI (Zhipu)'
    SILICONFLOW = '硅基流动 (SiliconFlow)'
    VOLCANO = '火山引擎 (Volcano)'
    GEMINI = 'Gemini'
    AZURE = 'Azure OpenAI'
    ANTHROPIC = 'Anthropic'
    OLLAMA = 'Ollama (本地)'
    CUSTOM = '自定义'
    RUNNINGHUB = 'RunningHub'  # RunningHub 国际站（配置在独立 rh_config.json）

# Ollama 提供商名称集合（兼容多种命名方式）
_OLLAMA_NAMES = {'Ollama', 'Ollama (本地)'}


def _is_ollama(provider: str) -> bool:
    """判断是否为 Ollama 提供商"""
    return provider in _OLLAMA_NAMES


def _is_local_url(url: str) -> bool:
    """判断 URL 是否指向本机（127.0.0.1 / localhost / 0.0.0.0）。"""
    u = (url or '').lower()
    return '127.0.0.1' in u or 'localhost' in u or '0.0.0.0' in u


# ==================== [0925 P0 LLM 硬超时] ====================
# 症状（云端人工测试 0924）：服务重启后 15-20 分钟起，扩写/分集/剧本的 LLM 调用
# 静默挂死——页面永远转圈，不报错也不出结果。老实现只对「本机」地址强制 300s，
# 其余路径直接吃调用方传的 timeout（或 httpx 默认），上游「accept 后不吐字节」时
# 没有任何一层能兜住。
# 现在统一成硬超时：连接 10s / 读 120s（env 可配）；本机大模型生成慢，
# 读超时默认给足 300s；每次 HTTP 往返再加一层墙钟总预算（asyncio.wait_for），
# 到点强制取消 → async with 退出即关连接 → 抛明确异常，绝不无限等。
_LLM_CONNECT_TIMEOUT = 10.0        # env: BB_LLM_CONNECT_TIMEOUT
_LLM_READ_TIMEOUT = 120.0          # env: BB_LLM_READ_TIMEOUT
_LLM_LOCAL_READ_TIMEOUT = 300.0    # env: BB_LLM_LOCAL_READ_TIMEOUT（本机地址的读超时下限）
_LLM_CALL_GRACE = 30.0              # 单次调用总预算 = 连接 + 读 + 本余量


def _env_float(name: str, default: float) -> float:
    try:
        v = float((os.environ.get(name) or '').strip() or default)
        return v if v > 0 else float(default)
    except (TypeError, ValueError):
        return float(default)


def _llm_timeouts(base_url: str = '') -> tuple:
    """LLM HTTP 超时口径：(connect, read) 秒。

    连接 10s / 读 120s（env 可配）；本机地址（127.0.0.1/localhost/0.0.0.0）
    的读超时默认放宽到 300s——本地 27B 生成 4096 tokens 要 2-3 分钟，这是老代码
    就有的口径。显式设了 BB_LLM_READ_TIMEOUT 时，本机也按显式值走（云端调参/测试用）。
    """
    connect = _env_float('BB_LLM_CONNECT_TIMEOUT', _LLM_CONNECT_TIMEOUT)
    read = _env_float('BB_LLM_READ_TIMEOUT', _LLM_READ_TIMEOUT)
    if _is_local_url(base_url) and not (os.environ.get('BB_LLM_READ_TIMEOUT') or '').strip():
        read = max(read, _env_float('BB_LLM_LOCAL_READ_TIMEOUT', _LLM_LOCAL_READ_TIMEOUT))
    return connect, read


def _call_budget(base_url: str = '') -> float:
    """单次 LLM 调用的墙钟硬上限（秒）；env BB_LLM_CALL_TIMEOUT 可覆盖。"""
    connect, read = _llm_timeouts(base_url)
    return _env_float('BB_LLM_CALL_TIMEOUT', connect + read + _LLM_CALL_GRACE)


def _make_client(**kwargs) -> httpx.AsyncClient:
    """创建 httpx.AsyncClient：统一硬超时口径（连接 10s / 读 120s，env 可配）。

    调用方传 float timeout 时不再直接采信，一律换成统一口径（老代码里 60s/180s 这类
    值只是「多久没数据算超时」，挡不住上游吊着连接不吐内容）；调用方传
    httpx.Timeout 实例时保留其显式槽位，只把 None 槽位补齐、连接槽收紧到 10s 上限。
    本机地址强制禁用代理。
    """
    base_url = kwargs.pop('base_url', '')
    connect, read = _llm_timeouts(base_url)
    t = kwargs.pop('timeout', None)
    if isinstance(t, httpx.Timeout):
        kwargs['timeout'] = httpx.Timeout(
            read if t.read is None else t.read,
            connect=connect if t.connect is None else min(connect, t.connect),
            write=read if t.write is None else t.write,
            pool=connect if t.pool is None else t.pool)
    else:
        kwargs['timeout'] = httpx.Timeout(read, connect=connect)
    if _is_local_url(base_url):
        kwargs['proxy'] = None
        kwargs['trust_env'] = False
    return httpx.AsyncClient(**kwargs)


class LLMError(Exception):
    """大模型调用错误"""
    def __init__(self, message: str, provider: Optional[str] = None, status_code: Optional[int] = None):
        self.message = message
        self.provider = provider
        self.status_code = status_code
        super().__init__(self.message)


class LLMCaller:
    """
    大模型调用工具类
    
    提供统一的大模型调用接口，支持多种提供商和模型类型。
    """
    
    # 提供商默认配置
    PROVIDER_CONFIG = {
        LLMProvider.OPENAI: {
            'base_url': 'https://api.openai.com/v1',
            'models': ['gpt-4o', 'gpt-4o-mini', 'gpt-4-turbo', 'gpt-3.5-turbo']
        },
        LLMProvider.DEEPSEEK: {
            'base_url': 'https://api.deepseek.com/v1',
            'models': ['deepseek-chat', 'deepseek-coder', 'deepseek-reasoner']
        },
        LLMProvider.ZHIPU: {
            'base_url': 'https://open.bigmodel.cn/api/paas/v4',
            'models': ['glm-4', 'glm-4-plus', 'glm-4-flash', 'glm-4v', 'glm-3-turbo']
        },
        LLMProvider.SILICONFLOW: {
            'base_url': 'https://api.siliconflow.cn/v1',
            'models': [
                'deepseek-ai/DeepSeek-V3',
                'deepseek-ai/DeepSeek-R1',
                'Qwen/Qwen2.5-72B-Instruct',
                'meta-llama/Meta-Llama-3.1-70B-Instruct'
            ]
        },
        LLMProvider.VOLCANO: {
            'base_url': 'https://ark.cn-beijing.volces.com/api/v3',
            'models': ['doubao-pro-4k', 'doubao-pro-32k']
        },
        LLMProvider.GEMINI: {
            'base_url': 'https://generativelanguage.googleapis.com/v1beta',
            'models': ['gemini-1.5-pro', 'gemini-1.5-flash']
        },
        LLMProvider.ANTHROPIC: {
            'base_url': 'https://api.anthropic.com/v1',
            'models': ['claude-3-opus', 'claude-3-sonnet', 'claude-3-5-sonnet']
        },
        LLMProvider.CUSTOM: {
            'base_url': '',
            'models': []
        }
    }
    
    def __init__(self, model_type: ModelType = ModelType.TEXT):
        """
        初始化大模型调用器
        
        Args:
            model_type: 模型类型（文本或视觉）
        """
        self.model_type = model_type
        self._config: Optional[Dict[str, Any]] = None
        self._override: Optional[Dict[str, Any]] = None   # [0916 顺延] 当前源的配置覆盖
        self._override: Optional[Dict[str, Any]] = None   # [0916 顺延] 当前源的配置覆盖
    
    def load_config(self, force_reload: bool = False) -> Dict[str, Any]:
        """加载API配置

        Args:
            force_reload: 是否强制重新加载配置（忽略缓存）
        """
        if self._config is not None and not force_reload:
            if self._override:   # [0916 顺延] 缓存命中也要合并源覆盖（不动缓存本体）
                merged = dict(self._config)
                merged.update(self._override)
                return merged
            return self._config

        if self.model_type == ModelType.TEXT:
            config_file = _config_file()
        else:
            config_file = CONFIG_DIR / 'vl_api_config.json'

        self._config = self._load_config_from_file(config_file)

        # ============ RunningHub 激活检查（rh_config.json 优先）============
        # 优先级：rh_config.json.active_for_* > api_config.json.provider='RunningHub'
        # 这样用户用 RH tab 的开关一键启用，不需要在 api_config.json 里建卡。
        if self._is_rh_active_in_rh_config():
            # 用 RH 覆盖当前 config
            self._config = self._overlay_rh_config(self._config)
        elif self._config.get('provider') == 'RunningHub' and _is_rh_official_base(
                self._config.get('base_url')):
            # 兼容：旧方式（api_config.json 里有 provider='RunningHub' 的卡）。
            # [1019 根治] 只有真正指向 RunningHub 官方域名的卡才叠加 RH 配置；
            # 外部中转/DeepSeek 卡即使 provider 标成 RunningHub，也保留卡自己的
            # base_url/key/model——否则用户的「语言 API 设置」会被静默忽略。
            self._config = self._overlay_rh_config(self._config)

        # [0910 副实例] BB_LOCAL_LLM_* 环境变量最高优先：只钉设置了它的实例，
        # 未设变量的实例（主实例 8087）行为不变。与 hw_policy 的单卡钉法同思路。
        if self.model_type == ModelType.TEXT and os.environ.get('BB_LOCAL_LLM_BASE', '').strip():
            env_base = os.environ.get('BB_LOCAL_LLM_BASE', '').strip().rstrip('/')
            self._config = dict(self._config)
            self._config['provider'] = '自定义'
            self._config['base_url'] = env_base
            self._config['api_key'] = os.environ.get('BB_LOCAL_LLM_KEY', '').strip() or self._config.get('api_key', '')
            self._config['model'] = os.environ.get('BB_LOCAL_LLM_MODEL', '').strip() or self._config.get('model', '')

        # [0916 顺延] 源覆盖最后合并（顺延源临时替换 provider/base_url/key/model 等）
        if self._override:
            self._config = dict(self._config)
            self._config.update(self._override)

        return self._config

    def _is_rh_active_in_rh_config(self) -> bool:
        """检查 rh_config.json 里 active_for_text/vision 是否为 True。

        [1019 打磨] 开关开着但该区域没 Key = 无效激活：不能拿空 Key 去覆盖
        用户卡里可用的本地/外部配置（实测视觉被覆盖成 RH 空 Key，本地 VL 反而闲置）。
        """
        if not RH_CONFIG_FILE.exists():
            return False
        rh_cfg = read_json(RH_CONFIG_FILE)

        region = rh_cfg.get('active_region', 'ai')
        block = rh_cfg.get(region, {})
        if not (block.get('enterprise_api_key') or block.get('consumer_api_key')):
            return False
        if self.model_type == ModelType.VISION:
            return bool(block.get('active_for_vision', False))
        return bool(block.get('active_for_text', False))

    def _overlay_rh_config(self, base_config: dict) -> dict:
        """
        把 rh_config.json 的内容叠加到基础 schema 上（仅 RunningHub 激活时调用）。

        合成结果：
          {
            'provider': 'RunningHub',
            'api_key': '<enterprise or consumer key>',
            'base_url': 'https://llm.runninghub.ai/v1',
            'model': '<llm_text_model 或 llm_vision_model>',
            'temperature': 0.7,  # RH 不存温度，复用 base 的
            'max_tokens': 4096, # RH 不存 max_tokens，复用 base 的
            'timeout': 120,     # RH 自己的超时（备用）
            'rh_active': True,  # 标记，让 _call_no_retry 走 rh_llm_async
          }
        """
        if not RH_CONFIG_FILE.exists():
            return base_config

        rh_cfg = read_json(RH_CONFIG_FILE)
        if not rh_cfg:
            return base_config

        region = rh_cfg.get('active_region', 'ai')
        region_cfg = rh_cfg.get(region, {})

        # key：优先企业级，否则消费级
        api_key = (
            region_cfg.get('enterprise_api_key', '').strip()
            or region_cfg.get('consumer_api_key', '').strip()
        )
        if not api_key:
            # [1019 打磨] 没 Key 的 RH 覆盖只会把可用卡换成空 Key 官方地址 → 不覆盖
            return base_config

        # 模型：按 model_type 选 text 或 vision
        if self.model_type == ModelType.VISION:
            model = region_cfg.get('llm_vision_model', 'glm-5v-turbo')
        else:
            model = region_cfg.get('llm_text_model', 'qwen/qwen3.7-max')

        timeout = region_cfg.get('timeout', 120)

        # 从 base_config 保留的字段：temperature/max_tokens/is_active（如果有）
        # 但 provider/api_key/base_url/model 必须强制覆盖（避免残留旧 provider）
        # base_url 必须按 active_region 动态选：之前硬编码成国际站，CN
        # 用户配 CN（active_for_text=true）也还是请求国际站 → CN 站请求不通。
        base_url = (
            'https://llm.runninghub.cn/v1' if region == 'cn'
            else 'https://llm.runninghub.ai/v1'
        )
        result = {}
        for k in ('temperature', 'max_tokens', 'is_active'):
            if k in base_config:
                result[k] = base_config[k]
        result.update({
            'provider': 'RunningHub',
            'api_key': api_key,
            'base_url': base_url,
            'model': model,
            'timeout': timeout,
            'rh_active': True,
        })
        return result

    def _load_config_from_file(self, config_file: Path) -> Dict[str, Any]:
        if not config_file.exists():
            if config_file.name == 'vl_api_config.json':
                old_file = CONFIG_DIR / 'api_config.json'
                if old_file.exists():
                    return self._load_old_format(old_file)
            return {}

        try:
            # [0921 补46 凭据保护] 助手读：api_key 密文自动解密（历史明文原样）
            data = read_json(config_file)

            if 'configs' in data:
                for cfg in data['configs']:
                    if cfg.get('is_active'):
                        return cfg
                return {}

            return self._load_old_format(config_file)
        except Exception:
            return {}

    def _load_old_format(self, config_file: Path) -> Dict[str, Any]:
        try:
            data = read_json(config_file)
            config_key = 'text' if self.model_type == ModelType.TEXT else 'vision'
            return data.get(config_key, {})
        except Exception:
            return {}

    def reload_config(self) -> Dict[str, Any]:
        """重新加载API配置（清除缓存）"""
        self._config = None
        return self.load_config()
    
    def get_provider(self) -> str:
        """获取当前配置的提供商"""
        config = self.load_config()
        return config.get('provider', 'OpenAI')
    
    def get_api_key(self) -> Optional[str]:
        """获取API Key"""
        config = self.load_config()
        return config.get('api_key')
    
    def get_base_url(self) -> str:
        """获取基础URL"""
        config = self.load_config()
        return config.get('base_url', 'https://api.openai.com/v1')
    
    def get_model(self) -> str:
        """获取模型名称"""
        config = self.load_config()
        return config.get('model', 'gpt-4o-mini')
    
    def get_temperature(self) -> float:
        """获取温度参数"""
        config = self.load_config()
        return config.get('temperature', 0.7)
    
    def get_max_tokens(self) -> int:
        """获取最大Token数"""
        config = self.load_config()
        return config.get('max_tokens', 4096)
    
    def _get_headers(self, provider: str, api_key: str) -> Dict[str, str]:
        """获取请求头"""
        headers = {
            'Content-Type': 'application/json'
        }
        
        if provider == 'Anthropic':
            headers['x-api-key'] = api_key
            headers['anthropic-version'] = '2023-06-01'
        elif provider == 'Gemini':
            pass  # Gemini 使用查询参数
        elif _is_ollama(provider):
            pass  # Ollama 不需要 Authorization header
        elif api_key:
            headers['Authorization'] = f'Bearer {api_key}'
        
        return headers
    
    async def test_connection(self) -> tuple[bool, str]:
        """
        测试API连接
        
        Returns:
            tuple: (是否成功, 消息)
        """
        api_key = self.get_api_key()
        base_url = self.get_base_url()
        provider = self.get_provider()
        
        if not api_key and not _is_ollama(provider):
            return False, '请先配置 API Key'
        
        if not base_url:
            return False, '请先配置基础 URL'
        
        try:
            headers = self._get_headers(provider, api_key)
            
            async with _make_client(base_url=base_url, timeout=30.0) as client:
                if provider == 'Gemini':
                    response = await client.get(
                        f'{base_url.rstrip("/")}/models?key={api_key}'
                    )
                elif _is_ollama(provider):
                    response = await client.get(
                        f'{base_url.rstrip("/")}/api/tags'
                    )
                else:
                    response = await client.get(
                        f'{base_url.rstrip("/")}/models',
                        headers=headers
                    )
            
            if response.status_code == 200:
                data = response.json()
                if _is_ollama(provider):
                    models_count = len(data.get('models', []))
                else:
                    models_count = len(data.get('data', []))
                return True, f'连接成功！获取到 {models_count} 个可用模型'
            else:
                error_msg = response.text[:200] if response.text else f'HTTP {response.status_code}'
                return False, f'连接失败: {error_msg}'
                
        except httpx.TimeoutException:
            return False, '连接超时，请检查网络或URL是否正确'
        except Exception as e:
            return False, f'连接失败: {str(e)[:100]}'
    
    async def call(self, prompt: str, system_prompt: Optional[str] = None,
                   temperature: Optional[float] = None, max_tokens: Optional[int] = None,
                   stream: bool = False) -> Union[str, AsyncGenerator[str, None]]:
        """
        调用大模型生成文本

        Args:
            prompt: 用户提示词
            system_prompt: 系统提示词
            temperature: 温度参数
            max_tokens: 最大Token数
            stream: 是否使用流式输出

        Returns:
            生成的文本（非流式）或文本流（流式）
        """
        # 流式不加重试（流式响应中途失败用户已看到部分内容，重试意义不大）
        if stream:
            return await self._call_no_retry(prompt, system_prompt, temperature, max_tokens, stream)

        # [0916 LLM故障顺延] 按优先级链逐源尝试：本机大脑挂了自动顺延云端，绝不留空跳过
        sources = self._failover_sources()
        last_exc: Optional[Exception] = None
        for src in sources:
            key = (src or {}).get('key') or 'primary'
            if _source_down(key):
                print('[LLMFailover] 跳过源 %s（冷却期内）' % key, flush=True)
                continue
            try:
                self._override = (src or {}).get('cfg')
                return await self._call_with_retry(prompt, system_prompt, temperature, max_tokens)
            except (LLMError, httpx.TimeoutException, httpx.HTTPError, RuntimeError) as e:
                _mark_source_down(key, str(e))
                last_exc = e
                continue
            finally:
                self._override = None
        raise last_exc if last_exc else LLMError('所有 LLM 源不可用', None)

    async def _call_with_retry(self, prompt, system_prompt, temperature, max_tokens):
        # 非流式加重试策略（按错误类型区分，避免在服务繁忙时无意义重试浪费时间和加重负担）：
        # - busy（429/503/504/service_unavailable/too busy/rate limit/overloaded）：
        #     上游整体繁忙，重试只增加负担。**只重试 1 次**（5s 后），不行就放弃。
        # - transient（timeout/connection error）：
        #     可能是网络抖动，**最多重试 2 次**（3s, 6s）。
        # - fatal（其它错误，如 API key 错误、参数错误等）：不重试，直接抛。
        #
        # 一次调用最多 3 次 API 请求（transient 路径）；最少 2 次（busy 路径）。
        import asyncio

        def _classify(msg_lower: str) -> str:
            if any(k in msg_lower for k in ['429', '503', '504', 'service_unavailable', 'too busy', 'rate limit', 'overloaded', 'capacity']):
                return 'busy'
            if any(k in msg_lower for k in ['timeout', 'timed out', 'connection reset', 'connection aborted', 'connection refused', 'network', 'reset by peer']):
                return 'transient'
            return 'fatal'

        # 重试计划：(kind, max_extra_retries, base_wait_seconds)
        # [0925 P0 硬超时] transient（超时/断连）改成**只重试 1 次**：超时后连接已关，
        # 下一次尝试是全新 client（换连接）；再失败就把明确的超时异常抛给上层弹通知，
        # 不再靠多次重试把页面拖在转圈里。
        retry_plan = {
            'transient': (1, 3),  # 重试 1 次，等待 3s
            'busy':      (1, 5),  # 重试 1 次，等待 5s
            'fatal':     (0, 0),  # 不重试
        }
        _c, _r = _llm_timeouts(self.get_base_url())

        for attempt in range(10):  # 硬上限避免死循环
            try:
                return await self._call_no_retry(prompt, system_prompt, temperature, max_tokens, stream=False)
            except (LLMError, httpx.TimeoutException, httpx.HTTPError) as e:
                kind = _classify(str(e).lower())
                max_retry, base_wait = retry_plan[kind]
                if max_retry == 0 or attempt >= max_retry:
                    # 不重试或已达上限：超时类错误换成明确口径（页面会弹「LLM 超时，请重试」）
                    if kind == 'transient' and ('timeout' in str(e).lower() or '超时' in str(e)):
                        raise LLMError(
                            'LLM 超时（timeout）：连接 %.0fs / 读 %.0fs，已自动重试 %d 次仍失败，请重试'
                            % (_c, _r, attempt)) from e
                    raise
                wait = base_wait * (2 ** attempt)
                print(f'[LLMCaller] {kind} 错误（{str(e)[:60]}），{wait}s 后重试（第 {attempt + 1}/{max_retry} 次）…')
                await asyncio.sleep(wait)
        # 实际上不会到这里
        raise LLMError('未知错误', None)

    def _failover_sources(self) -> List[Dict[str, Any]]:
        """[0916 LLM故障顺延] 优先级链：当前激活配置 → 其他 api_config 卡 → RH 各区域（有Key才纳入）。
        llm_priority.json 可重排/启停（设置页维护）。返回 [{'key','name','cfg'}]，cfg=None=当前配置。"""
        if self.model_type != ModelType.TEXT:
            return [None]
        srcs: List[Dict[str, Any]] = [{'key': 'primary', 'name': '当前激活配置', 'cfg': None}]
        try:
            cards = (read_json(_config_file()) or {}).get('configs') or []
            active_id = next((c.get('id') for c in cards if c.get('is_active')), None)
            for c in cards:
                if c.get('id') == active_id or not (c.get('base_url') or '').strip():
                    continue
                if c.get('provider') == 'RunningHub' and _is_rh_official_base(c.get('base_url')):
                    continue  # 官方 RH 走区域源，不走卡；外部中转卡仍作为普通源参与顺延
                srcs.append({'key': 'api:%s' % c.get('id'),
                             'name': c.get('name') or (c.get('provider') or 'API'),
                             'cfg': {'provider': c.get('provider') or '自定义',
                                     'base_url': c.get('base_url'),
                                     'api_key': c.get('api_key') or '',
                                     'model': c.get('model') or ''}})
        except Exception as ex:
            print('[LLMFailover] 读 api_config 卡失败(忽略):', ex, flush=True)
        try:
            from core.rh_llm import _get_api_key
            for region, label in (('cn', 'RunningHub国内站'), ('ai', 'RunningHub国际站')):
                if (_get_api_key(region) or '').strip():
                    srcs.append({'key': 'rh:%s' % region, 'name': label,
                                 'cfg': {'provider': 'RunningHub', 'rh_region': region}})
        except Exception:
            pass
        order = _load_priority()
        if order:
            rank = {o.get('key'): i for i, o in enumerate(order) if o.get('enabled', True)}
            disabled = {o.get('key') for o in order if not o.get('enabled', True)}
            srcs = [s for s in srcs if s['key'] not in disabled]
            srcs.sort(key=lambda s: rank.get(s.get('key'), 999))
        return srcs

    async def _call_no_retry(self, prompt, system_prompt, temperature, max_tokens, stream):
        """单次无重试的内部调用（重试逻辑由 call() 包裹）"""
        config = self.load_config()
        provider = config.get('provider', 'OpenAI')

        # ============ RunningHub 特殊路径 ============
        # RH 配置在独立 rh_config.json（key/模型），但 LLMCaller 把 provider='RunningHub'
        # 视作激活标志。调 core.rh_llm 走 OpenAI 兼容协议。
        # RH streaming 由 rh_llm_call_sync 内部已处理（yield SSE chunk 后 join）。
        # 这里 _stream_call 拿不到 generator（因为是同步 join 后的 str），
        # 所以 RH 不支持异步流式（业务侧 stream=False 即可，不影响常规调用）。
        # [1019 根治] 只有真正激活的 RH 源（rh_active=True，来自 rh_config 覆盖
        # 或官方域名卡）才走 RH 通道。外部中转卡虽然 provider 可能写着
        # RunningHub，也必须走下面的 OpenAI 兼容直连，用卡里的 base_url/key/model。
        if provider == 'RunningHub' and config.get('rh_active'):
            from core.rh_llm import rh_llm_call_async
            # 诊断：打印实际传给 RH 的 max_tokens，方便对比 DeepSeek 路径
            print(
                f'[LLMCaller→RH] provider=RunningHub, model={config.get("model")}, '
                f'max_tokens={max_tokens}, timeout=60.0',
                flush=True,
            )
            _rh_region = config.get('rh_region')
            return await rh_llm_call_async(
                prompt=prompt,
                system_prompt=system_prompt,
                temperature=temperature,
                max_tokens=max_tokens,
                timeout=60.0,
                region=_rh_region,
                force_remote=bool(_rh_region),
            )

        api_key = config.get('api_key')
        base_url = config.get('base_url', 'https://api.openai.com/v1')
        model = config.get('model', 'gpt-4o-mini')

        if not api_key and not _is_ollama(provider):
            raise LLMError('API Key 未配置', provider)

        temperature = temperature if temperature is not None else config.get('temperature', 0.7)
        max_tokens = max_tokens if max_tokens is not None else config.get('max_tokens', 4096)

        # 诊断：打印实际传给 DeepSeek 路径的 max_tokens，方便对比 RH 路径
        print(
            f'[LLMCaller→DeepSeek] provider={provider}, model={model}, '
            f'max_tokens={max_tokens}, stream={stream}',
            flush=True,
        )

        if stream:
            return self._stream_call(provider, api_key, base_url, model, prompt, system_prompt, temperature, max_tokens)
        # [0925 P0 硬超时] 每次 HTTP 往返加一层墙钟硬预算：到点强制取消 → async with 退出
        # 即关连接 → 抛 LLMError（含「超时/timeout」字样，上层会弹通知）。
        # 为什么 httpx 的读超时不够：上游若靠 SSE 心跳/keep-alive 吊着连接，
        # 读超时永远不触发；wait_for 是唯一能兜住「吊着不吐内容」的一层。
        _budget = _call_budget(base_url)
        try:
            return await asyncio.wait_for(
                self._non_stream_call(provider, api_key, base_url, model, prompt,
                                      system_prompt, temperature, max_tokens),
                timeout=_budget)
        except asyncio.TimeoutError as _te:
            _c, _r = _llm_timeouts(base_url)
            print('[LLMCaller] LLM 调用硬超时（连接 %.0fs / 读 %.0fs / 总预算 %.0fs），已关闭连接'
                  % (_c, _r, _budget), flush=True)
            raise LLMError(
                'LLM 超时（timeout）：连接 %.0fs / 读 %.0fs / 总预算 %.0fs，已关闭连接，请重试'
                % (_c, _r, _budget), provider) from _te
    
    async def _non_stream_call(self, provider: str, api_key: str, base_url: str, model: str,
                               prompt: str, system_prompt: Optional[str], temperature: float,
                               max_tokens: int) -> str:
        """非流式调用"""
        # [0910 副实例] BB_LOCAL_LLM_* 钉住的外部 API 走内部流式汇聚：
        # 外部中转网关（openresty）对长文非流式响应会 504 掐死（实测第3次扩写栽在
        # 网关层而非客户端），流式稳过；汇聚完仍返回完整字符串，业务侧零改动。
        _env_base = os.environ.get('BB_LOCAL_LLM_BASE', '').strip().rstrip('/')
        if _env_base and base_url.rstrip('/') == _env_base and provider != 'Anthropic':
            _tmo = float(os.environ.get('BB_LOCAL_LLM_TIMEOUT', '').strip() or 300.0)
            # [0925 P0 硬超时] 显式设了 BB_LLM_READ_TIMEOUT 就以它为准；否则保留
            # BB_LOCAL_LLM_TIMEOUT 的宽松口径（这条路径是外部中转网关，长文生成慢）。
            _cn, _rd = _llm_timeouts(base_url)
            _tmo = _rd if (os.environ.get('BB_LLM_READ_TIMEOUT') or '').strip() else max(_tmo, _rd)
            _msgs = []
            if system_prompt:
                _msgs.append({'role': 'system', 'content': system_prompt})
            _msgs.append({'role': 'user', 'content': prompt})
            _pl = {
                'model': model,
                'messages': _msgs,
                'temperature': temperature if temperature is not None else 0.7,
                'max_tokens': max_tokens,
                'stream': True,
            }
            _out = []
            _hs = self._get_headers(provider, api_key)
            async with _make_client(base_url=base_url, timeout=httpx.Timeout(
                    _tmo, connect=_cn)) as client:
                async with client.stream(
                        'POST', f'{base_url}/chat/completions',
                        headers={**_hs, 'Accept': 'text/event-stream'},
                        json=_pl) as resp:
                    if resp.status_code != 200:
                        raise LLMError(
                            'API调用失败(HTTP %d): %s' % (resp.status_code,
                                                          (await resp.aread())[:200]),
                            provider, resp.status_code)
                    async for line in resp.aiter_lines():
                        if not line.startswith('data:'):
                            continue
                        data = line[5:].strip()
                        if data == '[DONE]':
                            break
                        try:
                            _d = json.loads(data)['choices'][0]['delta'].get('content')
                            if _d:
                                _out.append(_d)
                        except (json.JSONDecodeError, KeyError, IndexError, TypeError):
                            pass
            return ''.join(_out)

        headers = self._get_headers(provider, api_key)
        
        if provider == 'Anthropic':
            messages = []
            if system_prompt:
                messages.append({'role': 'user', 'content': f"{system_prompt}\n\n{prompt}"})
            else:
                messages.append({'role': 'user', 'content': prompt})
            
            payload = {
                'model': model,
                'messages': messages,
                'temperature': temperature,
                'max_tokens': max_tokens
            }
            
            async with _make_client(base_url=base_url, timeout=60.0) as client:
                response = await client.post(
                    f'{base_url.rstrip("/")}/messages',
                    headers=headers,
                    json=payload
                )
        
        elif _is_ollama(provider):
            messages = []
            if system_prompt:
                messages.append({'role': 'system', 'content': system_prompt})
            messages.append({'role': 'user', 'content': prompt})
            
            payload = {
                'model': model,
                'messages': messages,
                'options': {
                    'temperature': temperature,
                    'num_predict': max_tokens
                }
            }
            
            async with _make_client(base_url=base_url, timeout=120.0) as client:
                async with client.stream(
                    'POST',
                    f'{base_url.rstrip("/")}/api/chat',
                    headers=headers,
                    json=payload
                ) as response:
                    if response.status_code != 200:
                        error_msg = await response.aread()
                        error_msg = error_msg.decode('utf-8')[:500]
                        raise LLMError(f'API调用失败: {error_msg}', provider)
                    
                    full_response = ""
                    async for line in response.aiter_lines():
                        if not line or line.strip() == '':
                            continue
                        try:
                            chunk = json.loads(line)
                            if 'message' in chunk:
                                content = chunk['message'].get('content', '')
                                full_response += content
                            if chunk.get('done', False):
                                break
                        except json.JSONDecodeError:
                            pass
                    return full_response
        else:
            messages = []
            if system_prompt:
                messages.append({'role': 'system', 'content': system_prompt})
            messages.append({'role': 'user', 'content': prompt})

            payload = {
                'model': model,
                'messages': messages,
                'temperature': temperature,
                'max_tokens': max_tokens
            }

            # DeepSeek V4 / Claude 等推理模型默认开启思考模式（默认 effort='high'），
            # 思考过程会消耗大量 token（动辄吃掉几千），最终回答被截断 → content 留空。
            # 这里对 DeepSeek / DeepSeek 兼容模型显式关掉思考模式。
            # DeepSeek V4 官方支持的关闭方式：{"thinking": {"type": "disabled"}}
            # 其他 OpenAI 兼容 provider 不识别会直接忽略 → 安全。
            _is_deepseek = (
                'deepseek' in model.lower()
                or 'deepseek' in base_url.lower()
            )
            if _is_deepseek:
                payload['thinking'] = {'type': 'disabled'}

            # llama-server 本地 Qwen3 等模型也会默认开思考模式（/think），
            # 导致 4096 tokens 全被 reasoning 吃光、content 为空。
            # 通过 chat_template_kwargs 关掉 enable_thinking。
            if _is_local_url(base_url):
                payload.setdefault('chat_template_kwargs', {})['enable_thinking'] = False

            # [0910 副实例] 读超时默认 60s；副实例走外部 API 补长文扩写（BB_LOCAL_LLM_TIMEOUT），
            # 未设变量的实例维持原值。
            _req_timeout = float(
                os.environ.get('BB_LOCAL_LLM_TIMEOUT', '').strip() or 60.0
            )
            async with _make_client(base_url=base_url, timeout=_req_timeout) as client:
                response = await client.post(
                    f'{base_url.rstrip("/")}/chat/completions',
                    headers=headers,
                    json=payload
                )

            if response.status_code != 200:
                error_msg = response.text[:200]
                raise LLMError(f'API调用失败: {error_msg}', provider, response.status_code)

            data = response.json()

            # 检查 API 返回的 error 字段（有些 API 200 状态码也带 error）
            if data.get('error'):
                err = data['error']
                err_msg = err.get('message', str(err)) if isinstance(err, dict) else str(err)
                raise LLMError(f'API调用失败: {err_msg}', provider)

            # 检查 choices 是否存在且非空
            choices = data.get('choices')
            if not choices or not isinstance(choices, list) or len(choices) == 0:
                raise LLMError(f'API返回choices为空: {str(data)[:200]}', provider)

            message = choices[0].get('message', {})
            content = message.get('content')

            # content 可能是 None（限流/模型拒绝）或空字符串（推理模型思考模式占满
            # token、最终回复被截断、或被安全过滤吞掉）。两种情况都先尝试
            # reasoning_content 兜底（DeepSeek V4 / Claude 等推理模型常见）。
            if content is None or (isinstance(content, str) and not content.strip()):
                reasoning = message.get('reasoning_content')
                if reasoning and reasoning.strip():
                    print(
                        f'[LLMCaller] content 为空，用 reasoning_content 兜底 '
                        f'（provider={provider}，reasoning={len(reasoning)} 字）',
                        flush=True,
                    )
                    content = reasoning
                else:
                    if content is None:
                        raise LLMError(
                            f'API返回content为null: {str(data)[:200]}', provider
                        )
                    raise LLMError(
                        f'API返回content为空字符串: {str(data)[:200]}', provider
                    )

            if not isinstance(content, str):
                content = str(content)

            if len(content.strip()) == 0:
                raise LLMError(f'API返回content为空字符串: {str(data)[:200]}', provider)

            return content
    
    async def _stream_call(self, provider: str, api_key: str, base_url: str, model: str,
                           prompt: str, system_prompt: Optional[str], temperature: float, 
                           max_tokens: int) -> AsyncGenerator[str, None]:
        """流式调用"""
        headers = self._get_headers(provider, api_key)
        
        if provider == 'Anthropic':
            messages = []
            if system_prompt:
                messages.append({'role': 'user', 'content': f"{system_prompt}\n\n{prompt}"})
            else:
                messages.append({'role': 'user', 'content': prompt})
            
            payload = {
                'model': model,
                'messages': messages,
                'temperature': temperature,
                'max_tokens': max_tokens,
                'stream': True
            }
            if _is_local_url(base_url):
                payload.setdefault('chat_template_kwargs', {})['enable_thinking'] = False

            headers['Accept'] = 'text/event-stream'

            async with _make_client(base_url=base_url, timeout=120.0) as client:
                async with client.stream(
                    'POST',
                    f'{base_url.rstrip("/")}/messages',
                    headers=headers,
                    json=payload
                ) as response:
                    async for line in response.aiter_lines():
                        if line.startswith('data: '):
                            data = line[6:]
                            if data == '[DONE]':
                                break
                            try:
                                chunk = json.loads(data)
                                if 'choices' in chunk:
                                    delta = chunk['choices'][0].get('delta', {})
                                    content = delta.get('content', '')
                                    if content:
                                        yield content
                            except json.JSONDecodeError:
                                pass
        
        elif _is_ollama(provider):
            messages = []
            if system_prompt:
                messages.append({'role': 'system', 'content': system_prompt})
            messages.append({'role': 'user', 'content': prompt})
            
            payload = {
                'model': model,
                'messages': messages,
                'options': {
                    'temperature': temperature,
                    'num_predict': max_tokens
                },
                'stream': True
            }
            
            async with _make_client(base_url=base_url, timeout=120.0) as client:
                async with client.stream(
                    'POST',
                    f'{base_url.rstrip("/")}/api/chat',
                    headers=headers,
                    json=payload
                ) as response:
                    async for line in response.aiter_lines():
                        if not line or line.strip() == '':
                            continue
                        try:
                            chunk = json.loads(line)
                            if 'message' in chunk:
                                content = chunk['message'].get('content', '')
                                if content:
                                    yield content
                            if chunk.get('done', False):
                                break
                        except json.JSONDecodeError:
                            pass
        
        else:
            messages = []
            if system_prompt:
                messages.append({'role': 'system', 'content': system_prompt})
            messages.append({'role': 'user', 'content': prompt})
            
            payload = {
                'model': model,
                'messages': messages,
                'temperature': temperature,
                'max_tokens': max_tokens,
                'stream': True
            }
            if _is_local_url(base_url):
                payload.setdefault('chat_template_kwargs', {})['enable_thinking'] = False

            headers['Accept'] = 'text/event-stream'

            async with _make_client(base_url=base_url, timeout=120.0) as client:
                async with client.stream(
                    'POST',
                    f'{base_url.rstrip("/")}/chat/completions',
                    headers=headers,
                    json=payload
                ) as response:
                    async for line in response.aiter_lines():
                        if line.startswith('data: '):
                            data = line[6:]
                            if data == '[DONE]':
                                break
                            try:
                                chunk = json.loads(data)
                                if 'choices' in chunk:
                                    delta = chunk['choices'][0].get('delta', {})
                                    content = delta.get('content', '')
                                    if content:
                                        yield content
                            except json.JSONDecodeError:
                                pass
    
    async def expand_prompt(self, user_prompt: str, 
                           system_prompt: str = None,
                           temperature: float = 1.0) -> str:
        """
        扩展提示词
        
        Args:
            user_prompt: 用户输入的原始提示词
            system_prompt: 系统提示词（可选）
            temperature: 温度参数 (默认 1.0, 越高越随机)
            
        Returns:
            扩展后的提示词
        """
        default_system = """你是一位专业的AI绘画提示词工程师，擅长将简短描述转化为高质量、细节丰富的提示词。

请按照以下步骤处理用户输入：
1. 分析理解：识别用户输入的核心主题和关键元素；确定画面类型；提取已有的视觉细节、风格倾向和情感基调。
2. 结构化扩展：主体描述、场景环境、构图视角、光影氛围、风格化、质量标签。
3. 智能补全：当用户输入缺少关键元素时，基于主题自动补充合理的场景、光源、环境氛围等；确保补充内容与主题风格协调一致；保持原始意图的同时，丰富画面的叙事性和视觉层次。
4. 输出格式：使用自然流畅的语言描述；按照视觉重要性排序元素；直接输出完整提示词；控制提示词长度在适当范围内。

重要要求：
- 请使用【中文】输出扩展后的提示词
- 不要使用英文描述

请直接返回扩展后的完整提示词，不需要解释你的思考过程或添加额外说明。"""
        
        full_system = system_prompt or default_system
        
        return await self.call(
            prompt=user_prompt,
            system_prompt=full_system,
            temperature=temperature,
            max_tokens=4096,
            stream=False
        )


def _byo_current_user() -> Optional[str]:
    """[0921 补49 BYO] 当前用户名；取不到（线程/未登录）返回 None → 调用方回落平台默认。"""
    try:
        try:
            from utils.auth_local import current_username
        except ImportError:
            from src.utils.auth_local import current_username
        return current_username() or None
    except Exception:
        return None


def get_llm_caller(model_type: ModelType = ModelType.TEXT,
                   user: Optional[str] = None) -> LLMCaller:
    """
    获取大模型调用器实例

    Args:
        model_type: 模型类型
        user: [0921 补46] 用户名。给了且该用户**启用**了自带模型（bb_user_llm 表，
              base_url/model/key 齐），就用用户自己的模型顶掉平台默认（走 _override
              机制，与顺延源同一条合并路径、优先级最高）；没配/没启用/用户库异常
              → 平台默认（原行为，一字不改）。

    Returns:
        LLMCaller 实例
    """
    if user == 'auto':   # [0921 补49 BYO] 哨兵：按当前请求上下文解析（线程里解析不到 → 回落平台默认）
        user = _byo_current_user()
    caller = LLMCaller(model_type=model_type)
    if user:
        try:
            try:
                from utils import user_db as _UDB
            except ImportError:
                from src.utils import user_db as _UDB
            # [0922 按用途设API] 先查「按用途」的行，再回落默认（调用方不用改：purpose 由 model_type 推出）
            _purpose = 'vision' if model_type == ModelType.VISION else 'text'
            uc = None
            try:
                uc = _UDB.get_user_llm_fn(user, _purpose)
            except Exception:
                uc = None
            if not uc:
                uc = _UDB.get_user_llm(user)
            if uc and uc.get('enabled') and (uc.get('base_url') or '').strip() \
                    and (uc.get('model') or '').strip() and (uc.get('api_key') or '').strip():
                ov = {'provider': (uc.get('provider') or '自定义'),
                      'base_url': (uc.get('base_url') or '').strip().rstrip('/'),
                      'api_key': (uc.get('api_key') or '').strip(),
                      'model': (uc.get('model') or '').strip()}
                if uc.get('temperature') is not None:
                    ov['temperature'] = float(uc['temperature'])
                if uc.get('max_tokens'):
                    ov['max_tokens'] = int(uc['max_tokens'])
                caller._override = ov
        except Exception:
            pass  # 用户库不在/表没建好 → 平台默认，别让 BYO 拖垮调用
    return caller


async def test_text_connection() -> tuple[bool, str]:
    """测试文本模型连接"""
    caller = LLMCaller(ModelType.TEXT)
    return await caller.test_connection()


async def test_vision_connection() -> tuple[bool, str]:
    """测试视觉模型连接"""
    caller = LLMCaller(ModelType.VISION)
    return await caller.test_connection()


async def expand_text_prompt(user_prompt: str, system_prompt: str = None,
                             user: Optional[str] = None) -> str:
    """
    扩展文本提示词（便捷函数）

    Args:
        user_prompt: 用户输入的提示词
        system_prompt: 自定义系统提示词
        user: [0921 补49 BYO] 用户名；传 'auto' 按当前请求上下文解析（线程里解析不到 → 回落平台默认）

    Returns:
        扩展后的提示词
    """
    if user == 'auto':
        user = _byo_current_user()
    caller = get_llm_caller(ModelType.TEXT, user=user)
    return await caller.expand_prompt(user_prompt, system_prompt)


async def analyze_image_with_vision(image_path: str = None, prompt: str = None, system_prompt: str = None, image_base64: str = None, extra_images: list = None) -> str:
    """
    使用视觉模型分析图片

    Args:
        image_path: 主图片文件路径（可选，与image_base64二选一）
        prompt: 分析提示词（可选）
        system_prompt: 系统提示词（可选）
        image_base64: 主图片base64数据（可选，与image_path二选一）
        extra_images: 额外图片路径列表（可选，用于多图场景）

    Returns:
        分析结果文本
    """
    import base64
    import time

    max_retries = 2
    last_error = None

    for retry in range(max_retries):
        try:
            caller = LLMCaller(ModelType.VISION)
            config = caller.load_config()
            provider = config.get('provider', 'OpenAI')

            # ============ RunningHub 视觉特殊路径 ============
            # [1019 根治] 同文本路径：只认真正激活的 RH 源，外部中转卡走通用直连。
            if provider == 'RunningHub' and config.get('rh_active'):
                from core.rh_llm import rh_llm_analyze_image_async
                # extra_images 拼成单 prompt（RH 一次最多 1 张主图 + 几张附图；
                # rh_llm_analyze_image_sync 内部只读 image_path，extra_images
                # 需要业务侧自行处理。本实现走简化路径：只传首图）
                if extra_images:
                    # 把额外图片的描述一并写进 prompt
                    pass  # RH 单图模型，extra_images 暂不支持
                # 主图 prompt
                default_v_prompt = prompt or '请详细描述这张图片。'
                return await rh_llm_analyze_image_async(
                    image_path=image_path or '',
                    prompt=default_v_prompt,
                    system_prompt=system_prompt,
                    timeout=60.0,
                )

            api_key = config.get('api_key')
            base_url = config.get('base_url', 'https://api.openai.com/v1')
            model = config.get('model', 'gpt-4o-mini')

            if not api_key and not _is_ollama(provider):
                raise LLMError('视觉API Key 未配置', provider)

            # 获取主图片base64数据
            if image_base64:
                if image_base64.startswith('data:'):
                    image_data = image_base64.split(',', 1)[1]
                else:
                    image_data = image_base64
            elif image_path:
                try:
                    with open(image_path, 'rb') as f:
                        image_data = base64.b64encode(f.read()).decode('utf-8')
                except Exception as e:
                    raise LLMError(f'读取图片失败: {str(e)}', provider)
            else:
                raise LLMError('必须提供image_path或image_base64参数', provider)

            # 收集所有图片的 base64（主图 + 额外图）
            all_image_data = [image_data]
            if extra_images:
                for img_path in extra_images:
                    try:
                        with open(img_path, 'rb') as f:
                            all_image_data.append(base64.b64encode(f.read()).decode('utf-8'))
                    except Exception as e:
                        raise LLMError(f'读取额外图片失败: {str(e)}', provider)

            # 默认提示词
            default_prompt = prompt or """请详细分析这张图片，生成一段可以直接用于AI绘图的中文自然语言描述。

请按以下顺序描述：
1. 主体：人物/物体的主要特征、姿态、表情、服饰等
2. 场景/环境：背景、场景氛围、光线条件
3. 风格与氛围：艺术风格、整体色调、情感基调
4. 光影与色彩：光源方向、明暗对比、主色调
5. 构图与技术：视角、景深、画面比例

要求：
- 使用流畅的中文自然语言
- 不要使用项目符号或列表
- 不要添加任何解释说明
- 直接输出描述文本"""

            headers = caller._get_headers(provider, api_key)

            # 构建包含图片的消息
            if _is_ollama(provider):
                # Ollama 格式
                messages = []
                if system_prompt:
                    messages.append({'role': 'system', 'content': system_prompt})
                messages.append({
                    'role': 'user',
                    'content': default_prompt,
                    'images': all_image_data
                })

                payload = {
                    'model': model,
                    'messages': messages,
                    'options': {
                        'temperature': 0.7,
                        'num_predict': 2048
                    },
                    'stream': False
                }

                async with _make_client(base_url=base_url, timeout=180.0) as client:
                    response = await client.post(
                        f'{base_url.rstrip("/")}/api/chat',
                        headers=headers,
                        json=payload
                    )

                if response.status_code != 200:
                    error_msg = response.text[:500]
                    raise LLMError(f'API调用失败: {error_msg}', provider)

                data = response.json()
                result = data.get('message', {}).get('content', '')

                if not result:
                    raise LLMError('API返回结果为空', provider)

                return result

            else:
                # OpenAI 兼容格式（支持多图）
                content = [{'type': 'text', 'text': default_prompt}]
                for img_b64 in all_image_data:
                    content.append({
                        'type': 'image_url',
                        'image_url': {
                            'url': f'data:image/jpeg;base64,{img_b64}'
                        }
                    })

                messages = []
                if system_prompt:
                    messages.append({'role': 'system', 'content': system_prompt})
                messages.append({'role': 'user', 'content': content})

                payload = {
                    'model': model,
                    'messages': messages,
                    'temperature': 0.7,
                    'max_tokens': 4096
                }
                if _is_local_url(base_url):
                    payload.setdefault('chat_template_kwargs', {})['enable_thinking'] = False

                async with _make_client(base_url=base_url, timeout=120.0) as client:
                    response = await client.post(
                        f'{base_url.rstrip("/")}/chat/completions',
                        headers=headers,
                        json=payload
                    )

                if response.status_code != 200:
                    error_msg = response.text[:200]
                    raise LLMError(f'API调用失败: {error_msg}', provider)

                data = response.json()

                # 检查 API 返回的 error 字段
                if data.get('error'):
                    err = data['error']
                    err_msg = err.get('message', str(err)) if isinstance(err, dict) else str(err)
                    raise LLMError(f'API调用失败: {err_msg}', provider)

                choices = data.get('choices')
                if not choices or not isinstance(choices, list) or len(choices) == 0:
                    raise LLMError(f'API返回choices为空: {str(data)[:200]}', provider)

                message = choices[0].get('message', {})
                result = message.get('content')

                if result is None:
                    reasoning = message.get('reasoning_content')
                    if reasoning:
                        result = reasoning
                    else:
                        raise LLMError(f'API返回content为null: {str(data)[:200]}', provider)

                if not isinstance(result, str):
                    result = str(result)

                if len(result.strip()) < 10:
                    raise LLMError(f'API返回结果太短或为空: {result[:50] if result else "empty"}', provider)

                return result

        except LLMError as e:
            err_msg = str(e).lower()
            # busy 类错误（429/503/service_unavailable/too busy）不重试，直接抛
            if any(k in err_msg for k in ['429', '503', '504', 'service_unavailable', 'too busy', 'rate limit', 'overloaded', 'capacity']):
                raise
            last_error = e
            if retry < max_retries - 1:
                print(f"第{retry + 1}次分析失败，{3}秒后重试...")
                await asyncio.sleep(3)
                continue
            raise
        except Exception as e:
            last_error = e
            if retry < max_retries - 1:
                print(f"分析出错: {str(e)}，{3}秒后重试...")
                await asyncio.sleep(3)
                continue
            raise LLMError(f'分析失败: {str(e)}', provider)

    raise LLMError('分析失败，请重试', provider)
