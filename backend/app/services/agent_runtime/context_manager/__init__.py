"""Context & Memory Runtime：平台级上下文窗口、工作记忆与记忆路由。

模块边界（任务书 §7）：

- ``policy``：模型窗口 / 输出预留 / 分级阈值；
- ``budget``：输入预算与分段配额；
- ``estimator``：确定性 Token 估算（标注估算来源，不伪装精确值）；
- ``compiler``：上下文 Section 收集、排序、去重与超限处理；
- ``compressor``：显式摘要中间件与紧急安全裁剪（不与 DeepAgents 默认摘要叠加）；
- ``snapshot``：Working Context 增量快照、版本、CAS 与恢复核验；
- ``adapters``：Goal / Work / Team / Document 权威状态适配。
"""
from .policy import ContextPolicy
from .budget import ContextBudget, Priority, SectionPlan
from .estimator import estimate_messages, estimate_text, estimate_tools
from .compiler import CompiledContext, ContextCompiler, ContextSection

__all__ = [
    "ContextPolicy",
    "ContextBudget",
    "Priority",
    "SectionPlan",
    "estimate_text",
    "estimate_messages",
    "estimate_tools",
    "CompiledContext",
    "ContextCompiler",
    "ContextSection",
]
