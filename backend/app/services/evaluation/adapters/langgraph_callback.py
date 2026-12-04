"""LangGraph / LangChain → DeepEval Callback 适配器（任务书 §5.1，路径 A）。

默认关闭。原因：
- 主路径使用 Platform Trace Adapter（路径 B），避免同一 Trial 重复采集与重复计分；
- DeepEval 4.3.x 的 Callback 依赖 confident-trace，可能尝试向默认 OTLP 端点导出；
  内网部署必须显式配置可接收端点后再开启，禁止未授权外传。
"""
from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from app.core.config import settings

from . import deepeval_compat as compat

logger = logging.getLogger(__name__)


def callback_enabled() -> bool:
    return bool(getattr(settings, "EVALUATION_DEEPEVAL_CALLBACK_ENABLED", False))


def build_evaluation_callback_handler(
    metadata: Optional[Dict[str, Any]] = None,
) -> Any:
    """为 Evaluation Run 构造 DeepEval CallbackHandler；普通对话不调用。"""
    if not callback_enabled():
        return None
    if not compat.is_available():
        logger.warning("DeepEval Callback 已启用但 DeepEval 不可用，跳过")
        return None
    try:
        from deepeval.integrations.langchain import CallbackHandler

        safe_metadata = dict(metadata or {})
        # 关联元数据不得包含密钥、密码、用户凭证
        for key in list(safe_metadata.keys()):
            if any(part in key.lower() for part in (
                    "key", "secret", "token", "password", "authorization",
                    "credential")):
                safe_metadata.pop(key, None)
        return CallbackHandler(
            name=str(safe_metadata.get("trace_name") or "evaluation-run"),
            metadata=safe_metadata,
            thread_id=str(safe_metadata.get("thread_id") or "") or None,
        )
    except Exception as exc:  # noqa: BLE001 Trace 故障不得影响 Agent 执行
        logger.warning("DeepEval CallbackHandler 构造失败，已降级: %s", exc)
        return None


def evaluation_trace_metadata(agent_config: Optional[Dict[str, Any]],
                              run_id: str) -> Dict[str, Any]:
    """从 Runner 注入的内部配置读取 Trace 关联元数据。"""
    payload = dict((agent_config or {}).get("_evaluation_trace") or {})
    if not payload:
        return {}
    payload.setdefault("agent_run_id", run_id)
    return payload
