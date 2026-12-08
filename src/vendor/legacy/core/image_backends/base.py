"""
图片生成后端基类

子类必须实现：
  - submit(request) -> task_id
  - poll(task_id) -> status dict
  - fetch_result(task_id) -> result dict
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import List, Optional, Dict, Any


@dataclass
class ImageGenRequest:
    """统一的生图请求。"""
    prompt: str = ''                    # 提示词
    negative_prompt: str = ''           # 反向提示词
    images: List[str] = field(default_factory=list)  # 参考图（base64 或 URL）
    aspect_ratio: str = '1:1'           # 比例：1:1 / 16:9 / ...（各后端自行映射到具体尺寸）
    image_size: str = '2K'              # 分辨率：1K / 2K / 4K
    size: str = '1024x1024'             # 具体像素，如 1024x1024 / 2048x2048（OpenAI 风格后端用）
    quality: str = 'auto'               # 质量：low / medium / high / auto
    n: int = 1                          # 生成数量
    extra: Dict[str, Any] = field(default_factory=dict)


@dataclass
class ImageGenResult:
    """统一的生图结果。"""
    status: str = 'pending'   # pending / running / success / failed / timeout
    images: List[str] = field(default_factory=list)   # 图片本地路径 / URL / base64
    error: str = ''
    raw: Dict[str, Any] = field(default_factory=dict)


class BaseImageBackend(ABC):
    """所有图生图后端的基类。"""

    name: str = 'base'
    icon: str = 'image'
    color: str = 'slate'

    def __init__(self, **kwargs):
        pass

    @abstractmethod
    def check_ready(self) -> str:
        """检查后端是否就绪。返回空字符串=就绪，否则返回错误提示。"""

    @abstractmethod
    def submit(self, request: ImageGenRequest) -> str:
        """提交任务，返回 task_id。"""

    @abstractmethod
    def poll(self, task_id: str) -> ImageGenResult:
        """轮询任务状态。"""

    @abstractmethod
    def fetch_result(self, task_id: str) -> ImageGenResult:
        """主动拉取任务结果。"""

    def run_sync(self, request: ImageGenRequest, timeout: int = 120, poll_interval: float = 2.0) -> ImageGenResult:
        """同步执行：submit → 轮询 → 拿到结果。"""
        import time
        task_id = self.submit(request)
        start = time.time()
        while time.time() - start < timeout:
            result = self.poll(task_id)
            if result.status == 'success':
                return self.fetch_result(task_id)
            if result.status == 'failed':
                return result
            time.sleep(poll_interval)
        return ImageGenResult(status='timeout', error=f'等待 {timeout}s 仍未完成')