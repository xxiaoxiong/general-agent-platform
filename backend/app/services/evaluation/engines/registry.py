"""Metric Engine Registry：引擎注册与解析（任务书 §4 / Phase 1）。

新增引擎只需实现 ``key`` 与 ``evaluate/evaluate_many``，在 Registry 注册即可；
业务代码不直接依赖具体引擎实现。
"""
from __future__ import annotations

from typing import Dict, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from ..adapters import deepeval_compat as compat
from .base import MetricEngine
from .custom_metric_engine import CustomMetricEngine
from .deepeval_engine import DeepEvalEngine
from .platform_verifier_engine import PlatformVerifierEngine


class MetricEngineRegistry:
    def __init__(self, db: Optional[AsyncSession] = None) -> None:
        self._engines: Dict[str, MetricEngine] = {
            "platform": PlatformVerifierEngine(),
            "custom": CustomMetricEngine(),
        }
        if db is not None:
            self._engines["deepeval"] = DeepEvalEngine(db)
        elif compat.is_available():
            # 无 DB 时仍允许注册（测试/纯函数场景），Judge 解析会返回结构化 error
            self._engines["deepeval"] = DeepEvalEngine(None)  # type: ignore[arg-type]

    def get(self, key: str) -> Optional[MetricEngine]:
        return self._engines.get(str(key or "").strip().lower())

    def keys(self) -> list[str]:
        return sorted(self._engines.keys())

    def status(self) -> dict:
        return {
            "engines": self.keys(),
            "deepeval": compat.metric_api_ok(),
        }


_registry: Optional[MetricEngineRegistry] = None


def get_registry(db: Optional[AsyncSession] = None) -> MetricEngineRegistry:
    """按 DB 会话构造 Registry（DeepEval Engine 需要会话解析 Judge）。"""
    if db is not None:
        return MetricEngineRegistry(db)
    global _registry
    if _registry is None:
        _registry = MetricEngineRegistry()
    return _registry
