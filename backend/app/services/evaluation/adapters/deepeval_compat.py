"""DeepEval 兼容层：环境隔离、可选导入与私有接口封装。

约束（任务书 §5.4 / §12）：
- 所有 DeepEval 私有字段（如 ``LLMTestCase._trace_dict``）只能在本模块操作；
- 锁定 DeepEval 版本并增加契约测试；业务代码不得直接触碰私有字段；
- 默认关闭遥测 / dotenv / 浏览器弹窗，且不接管平台全局 OTel Provider。
"""
from __future__ import annotations

import importlib
import logging
import os
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

PINNED_DEEPEVAL_VERSION = "4.3.7"

# 必须在 import deepeval 之前写入进程环境
_DEFAULT_ENV = {
    "DEEPEVAL_TELEMETRY_OPT_OUT": "1",
    "DEEPEVAL_DISABLE_DOTENV": "1",
    "CONFIDENT_OPEN_BROWSER": "0",
    "DEEPEVAL_GLOBAL_TRACER_PROVIDER": "0",
}


class DeepEvalCompatError(RuntimeError):
    pass


def ensure_deepeval_env() -> None:
    for key, value in _DEFAULT_ENV.items():
        os.environ.setdefault(key, value)


ensure_deepeval_env()

_deepeval_module = None
_deepeval_import_error: Optional[str] = None


def get_deepeval() -> Any:
    """可选导入 DeepEval；未安装时返回 None，不阻塞平台启动。"""
    global _deepeval_module, _deepeval_import_error
    if _deepeval_module is not None:
        return _deepeval_module
    try:
        ensure_deepeval_env()
        _deepeval_module = importlib.import_module("deepeval")
        return _deepeval_module
    except Exception as exc:  # noqa: BLE001 依赖缺失只影响 DeepEval 指标
        _deepeval_import_error = str(exc)
        logger.warning("DeepEval 不可用（DeepEval 指标将记为 error）: %s", exc)
        return None


def is_available() -> bool:
    return get_deepeval() is not None


def import_error() -> Optional[str]:
    get_deepeval()
    return _deepeval_import_error


def deepeval_version() -> str:
    module = get_deepeval()
    return str(getattr(module, "__version__", "") or "") if module else ""


def version_matches_pin() -> bool:
    return deepeval_version() == PINNED_DEEPEVAL_VERSION


def attach_trace(test_case: Any, trace_dict: Dict[str, Any]) -> None:
    """把平台 Trace 注入 DeepEval TestCase 的私有字段（唯一允许入口）。

    DeepEval 4.3.x 的 Trajectory 指标（TaskCompletion / StepEfficiency /
    PlanQuality / PlanAdherence）通过 ``test_case._trace_dict`` 读取轨迹。
    该接口属于私有契约，版本升级必须用契约测试验证。
    """
    if not hasattr(test_case, "_trace_dict"):
        raise DeepEvalCompatError(
            "当前 DeepEval 版本不支持 _trace_dict（请在 DeepEvalCompat 中适配）")
    try:
        setattr(test_case, "_trace_dict", trace_dict)
    except Exception as exc:  # noqa: BLE001
        raise DeepEvalCompatError(f"注入 Trace 失败: {exc}") from exc


def build_llm_test_case(**kwargs: Any) -> Any:
    """构造 LLMTestCase（延迟导入，避免未安装时导入失败）。"""
    from deepeval.test_case import LLMTestCase

    return LLMTestCase(**kwargs)


def build_tool_call(name: str, input_parameters: Optional[Dict[str, Any]] = None,
                    output: Any = None) -> Any:
    from deepeval.test_case import ToolCall

    return ToolCall(name=name, input_parameters=input_parameters or {},
                    output=output)


def build_conversational_test_case(turns: list) -> Any:
    from deepeval.test_case import ConversationalTestCase

    return ConversationalTestCase(turns=turns)


def build_turn(role: str, content: str) -> Any:
    from deepeval.test_case import Turn

    return Turn(role=role, content=content)


def metric_api_ok() -> Dict[str, Any]:
    """返回 DeepEval 可用性与版本契约信息（PoC / 健康检查）。"""
    return {
        "available": is_available(),
        "version": deepeval_version(),
        "pinned_version": PINNED_DEEPEVAL_VERSION,
        "version_matches_pin": version_matches_pin(),
        "import_error": import_error(),
        "env": {key: os.environ.get(key) for key in _DEFAULT_ENV},
    }
