"""应用上下文：把配置、会话工厂、存储适配器、探针打包，便于测试替换。"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from .config import Settings


@dataclass
class AppContext:
    settings: Settings
    session_factory: Callable
    storage: object
    clock: Callable

    @property
    def bucket(self) -> str:
        return getattr(self.storage, "bucket", "")


__all__ = ["AppContext"]
