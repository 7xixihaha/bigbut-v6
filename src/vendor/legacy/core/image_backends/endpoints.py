"""
RH 平台标准模型 API 的 endpoint 注册表 + payload 转换。

8 个端点 = 2 模型 × 2 渠道 × 2 任务：
  - 模型: 'pro' (全能图片 PRO) / 'g2' (全能图片 G-2)
  - 渠道: 'official' (官方稳定) / 'low' (低价渠道)
  - 任务: 't2i' (文生图) / 'i2i' (图生图)

UI 业务别名（用户看到的）：
  - 'pro' 模型 = "香蕉"（业务别名）
  - 'g2'  模型 = "GPT-2"（业务别名）

URL 路径规则：
  - PRO t2i 官方:  /openapi/v2/rhart-image-n-pro-official/text-to-image
  - PRO t2i 低价:  /openapi/v2/rhart-image-n-pro/text-to-image
  - PRO i2i 官方:  /openapi/v2/rhart-image-n-pro-official/edit
  - PRO i2i 低价:  /openapi/v2/rhart-image-n-pro/edit
  - G2  t2i 官方:  /openapi/v2/rhart-image-g-2-official/text-to-image
  - G2  t2i 低价:  /openapi/v2/rhart-image-g-2/text-to-image
  - G2  i2i 官方:  /openapi/v2/rhart-image-g-2-official/image-to-image
  - G2  i2i 低价:  /openapi/v2/rhart-image-g-2/image-to-image
"""

# 业务别名 → model key
MODEL_ALIAS = {
    'banana': 'pro',
    'gpt2': 'g2',
}
# 反向：model key → 业务别名
MODEL_DISPLAY = {
    'pro': ('香蕉', 'PRO 模型'),
    'g2': ('GPT-2', 'G-2 模型'),
}
# 渠道中文标签
CHANNEL_LABEL = {
    'official': '🛡️ 官方稳定',
    'low': '💸 低价渠道',
}
# 模型中文标签（用于 select）
MODEL_SELECT_LABEL = {
    'pro': '🍌 香蕉（PRO 模型）',
    'g2': '🎨 GPT-2（G-2 模型）',
}

# 端点注册表
# 字段说明：
#   submit_path  : 提交任务的 URL 路径
#   query_path   : 查询状态的 URL 路径
#   upload_path  : 上传文件的 URL 路径（图生图用）
#   output_dir   : 本地保存目录
#   quality_required : 是否必填 quality 字段
#   aspect_options   : 支持的 aspectRatio 枚举
#   resolution_options : 支持的 resolution 枚举
#   image_field : 图生图时图片字段名（'imageUrls'）
#   image_max_count : 最大图片数
#   image_max_size_mb : 单张图大小限制
ENDPOINTS = {
    # ============ PRO 模型 ============
    ('pro', 'official', 't2i'): {
        'submit_path': '/openapi/v2/rhart-image-n-pro-official/text-to-image',
        'query_path': '/openapi/v2/query',
        'upload_path': '/openapi/v2/media/upload/binary',
        'output_dir': 'output/rh/pro_official_t2i',
        'quality_required': False,
        'aspect_required': False,
        'aspect_options': ['1:1', '3:2', '2:3', '3:4', '4:3', '4:5', '5:4', '9:16', '16:9', '21:9'],
        'resolution_options': ['1k', '2k', '4k'],
        'image_field': None,
        'image_max_count': 0,
    },
    ('pro', 'low', 't2i'): {
        'submit_path': '/openapi/v2/rhart-image-n-pro/text-to-image',
        'query_path': '/openapi/v2/query',
        'upload_path': '/openapi/v2/media/upload/binary',
        'output_dir': 'output/rh/pro_low_t2i',
        'quality_required': False,
        'aspect_required': False,
        'aspect_options': ['1:1', '3:2', '2:3', '3:4', '4:3', '4:5', '5:4', '9:16', '16:9', '21:9'],
        'resolution_options': ['1k', '2k', '4k'],
        'image_field': None,
        'image_max_count': 0,
    },
    ('pro', 'official', 'i2i'): {
        'submit_path': '/openapi/v2/rhart-image-n-pro-official/edit',
        'query_path': '/openapi/v2/query',
        'upload_path': '/openapi/v2/media/upload/binary',
        'output_dir': 'output/rh/pro_official_i2i',
        'quality_required': False,
        'aspect_required': False,
        'aspect_options': ['1:1', '3:2', '2:3', '3:4', '4:3', '4:5', '5:4', '9:16', '16:9', '21:9'],
        'resolution_options': ['1k', '2k', '4k'],
        'image_field': 'imageUrls',
        'image_max_count': 10,
    },
    ('pro', 'low', 'i2i'): {
        'submit_path': '/openapi/v2/rhart-image-n-pro/edit',
        'query_path': '/openapi/v2/query',
        'upload_path': '/openapi/v2/media/upload/binary',
        'output_dir': 'output/rh/pro_low_i2i',
        'quality_required': False,
        'aspect_required': False,
        'aspect_options': ['1:1', '3:2', '2:3', '3:4', '4:3', '4:5', '5:4', '9:16', '16:9', '21:9'],
        'resolution_options': ['1k', '2k', '4k'],
        'image_field': 'imageUrls',
        'image_max_count': 10,
    },
    # ============ G-2 模型 ============
    ('g2', 'official', 't2i'): {
        'submit_path': '/openapi/v2/rhart-image-g-2-official/text-to-image',
        'query_path': '/openapi/v2/query',
        'upload_path': '/openapi/v2/media/upload/binary',
        'output_dir': 'output/rh/g2_official_t2i',
        'quality_required': True,    # ← G-2 官方必填 quality
        'aspect_required': False,
        'aspect_options': ['1:1', '1:2', '2:1', '1:3', '3:1', '2:3', '3:2', '3:4', '4:3', '4:5', '5:4', '9:16', '21:9', '9:21', '16:9'],
        'resolution_options': ['1k', '2k', '4k'],
        'image_field': None,
        'image_max_count': 0,
    },
    ('g2', 'low', 't2i'): {
        'submit_path': '/openapi/v2/rhart-image-g-2/text-to-image',
        'query_path': '/openapi/v2/query',
        'upload_path': '/openapi/v2/media/upload/binary',
        'output_dir': 'output/rh/g2_low_t2i',
        'quality_required': False,    # 低价版 quality 可选
        'aspect_required': False,
        'aspect_options': ['1:1', '3:2', '2:3', '5:4', '4:5', '16:9', '9:16', '21:9', '3:4', '4:3', '9:21', '2:1', '1:2', '3:1', '1:3'],
        'resolution_options': ['1k', '2k', '4k'],
        'image_field': None,
        'image_max_count': 0,
    },
    ('g2', 'official', 'i2i'): {
        'submit_path': '/openapi/v2/rhart-image-g-2-official/image-to-image',
        'query_path': '/openapi/v2/query',
        'upload_path': '/openapi/v2/media/upload/binary',
        'output_dir': 'output/rh/g2_official_i2i',
        'quality_required': True,    # ← G-2 官方必填 quality
        'aspect_required': False,
        'aspect_options': ['1:1', '1:2', '2:1', '1:3', '3:1', '2:3', '3:2', '3:4', '4:3', '4:5', '5:4', '9:16', '21:9', '9:21', '16:9'],
        'resolution_options': ['1k', '2k', '4k'],
        'image_field': 'imageUrls',
        'image_max_count': 10,
        'image_max_size_mb': 30,    # G-2 比 PRO 宽松：30MB
    },
    ('g2', 'low', 'i2i'): {
        'submit_path': '/openapi/v2/rhart-image-g-2/image-to-image',
        'query_path': '/openapi/v2/query',
        'upload_path': '/openapi/v2/media/upload/binary',
        'output_dir': 'output/rh/g2_low_i2i',
        'quality_required': False,
        'aspect_required': False,
        'aspect_options': ['1:1', '2:3', '3:2', '4:5', '5:4', '4:3', '3:4', '16:9', '9:16', '21:9', '9:21', '2:1', '1:2', '3:1', '1:3'],
        'resolution_options': ['1k', '2k', '4k'],
        'image_field': 'imageUrls',
        'image_max_count': 10,
        'image_max_size_mb': 30,
    },
}


def get_endpoint(model: str, channel: str, task: str) -> dict:
    """获取端点配置。model='pro'/'g2' channel='official'/'low' task='t2i'/'i2i'

    返回的 dict 会自动加上 'price_preview_path' 字段：
        = '/openapi/v2/price-preview' + submit_path 去掉 /openapi/v2 前缀
    """
    key = (model, channel, task)
    if key not in ENDPOINTS:
        raise ValueError(
            f'不支持的端点：model={model} channel={channel} task={task}。'
            f'支持的端点：{list(ENDPOINTS.keys())}'
        )
    ep = dict(ENDPOINTS[key])  # 浅拷贝避免污染
    # 价格预估路径：/openapi/v2/price-preview/{submit_path 去掉 /openapi/v2 前缀}
    sub = ep['submit_path']
    if sub.startswith('/openapi/v2/'):
        sub = sub[len('/openapi/v2'):]
    ep['price_preview_path'] = '/openapi/v2/price-preview' + sub
    return ep


def list_supported_models():
    """返回所有支持的 model key。"""
    return sorted({k[0] for k in ENDPOINTS.keys()})


def list_supported_channels():
    """返回所有支持的 channel。"""
    return sorted({k[1] for k in ENDPOINTS.keys()})


def list_supported_tasks():
    """返回所有支持的 task。"""
    return ['t2i', 'i2i']


def build_payload(ep: dict, prompt: str, aspect_ratio: str, resolution: str,
                  quality: str, image_urls: list = None) -> dict:
    """根据端点配置构造请求 payload。"""
    payload = {'prompt': prompt}

    # resolution（必填，按文档）
    if ep['quality_required'] and not quality:
        # G-2 官方必填 quality；resolution 也是必填
        raise ValueError('该端点要求 quality 必填')
    if resolution:
        payload['resolution'] = resolution

    # aspectRatio（可选）
    if aspect_ratio and aspect_ratio != 'auto' and aspect_ratio in ep['aspect_options']:
        payload['aspectRatio'] = aspect_ratio

    # quality（仅 G-2 官方必填）
    if ep['quality_required']:
        payload['quality'] = quality or 'medium'

    # imageUrls（仅图生图）
    if ep['image_field'] and image_urls:
        payload[ep['image_field']] = image_urls

    return payload


def get_base_url(region: str) -> str:
    """国内站 .cn / 国际站 .ai"""
    return 'https://www.runninghub.cn' if region == 'cn' else 'https://www.runninghub.ai'