"""日志与请求关联。"""

from __future__ import annotations

import logging
import sys

from app.core.config import get_settings


def setup_logging(level: str | None = None) -> None:
    numeric = getattr(logging, (level or get_settings().log_level).upper(), logging.INFO)
    root = logging.getLogger()
    if not root.handlers:
        logging.basicConfig(
            level=numeric,
            format="%(asctime)s %(levelname)s %(name)s %(message)s",
            stream=sys.stdout,
            force=True,
        )
    else:
        root.setLevel(numeric)
    # 第三方库日志降噪
    for name in ("httpx", "httpcore", "openai", "urllib3"):
        logging.getLogger(name).setLevel(logging.WARNING)
