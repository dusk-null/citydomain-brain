"""兼容导入路径；共享解析模型已下沉 Domain：app.domain.parsing。"""

from app.domain.parsing import ParsedRequest, RegionIntent

__all__ = ["ParsedRequest", "RegionIntent"]
