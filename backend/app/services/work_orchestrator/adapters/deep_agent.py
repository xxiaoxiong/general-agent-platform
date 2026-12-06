"""DeepAgents 执行器适配器（general/research/data_analysis/database/coding/business_action）。

复用现有 Agent 工厂、工具策略、Tool Ledger、Checkpoint、HITL 与预算；
不复制 RuntimeContext / RunWorker / EventBus。
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from app.core.config import settings
from app.services.agent_runtime.completion import _collect_evidence
from app.services.agent_runtime.context import ModelUsageCallback, messages_to_langchain
from app.services.agent_runtime.lifecycle import (
    STATUS_WAITING_APPROVAL, STATUS_WAITING_INPUT,
)
from app.services.agent_runtime.repositories import PersistenceError
from app.services.agent_runtime.repositories.errors import RunLeaseLost
from app.services.agent_runtime.tools.policy import (
    BudgetExceededError, ToolPolicyError,
)

from ..schemas import (
    WorkArtifactRef, WorkPlanRecord, WorkStep, WorkStepOutcome,
)
from .base import (
    StepRuntimeEnv, build_step_messages, collect_step_artifacts, failed_verification,
    load_step_text, step_status_for, summarize_outcome, unavailable_verification,
    verify_deep_step,
)

logger = logging.getLogger(__name__)


def _expected_artifacts(step: WorkStep, record: WorkPlanRecord) -> list[str]:
    """本步骤应作为交付物核验的文件路径。

    优先用步骤声明的 deliverables；步骤未声明时，从计划级 deliverables 中
    选择与本步骤匹配的文件（文件名出现在步骤标题/目标中），或在“单一文件交付
    且本步骤为 coding/general_agent”时沿用计划交付物。浏览器采集步骤不承担
    文件交付义务（文件通常由后续步骤生成）。
    """
    from app.services.work_orchestrator.verification import _deliverable_is_file

    declared = [
        str(item) for item in (step.deliverables or [])
        if _deliverable_is_file(str(item))
    ]
    if declared:
        return declared
    if step.executor_profile == "browser_automation":
        return []
    names = [
        str(item) for item in (record.plan.deliverables or [])
        if _deliverable_is_file(str(item))
    ]
    text = f"{step.title}\n{step.objective}".casefold()
    matched = [
        name for name in names
        if name.replace("\\", "/").rsplit("/", 1)[-1].casefold() in text
    ]
    if matched:
        return matched
    if len(names) == 1 and step.executor_profile in {"coding", "general_agent"}:
        return names
    return []


class DeepAgentAdapter:
    """全部通用能力域都由同一个 DeepAgents 引擎承接，只是执行配置不同。"""

    async def execute(
        self,
        step: WorkStep,
        record: WorkPlanRecord,
        env: StepRuntimeEnv,
        *,
        resume: dict[str, Any] | None = None,
        attempt: int = 1,
    ) -> WorkStepOutcome:
        from app.services.agent_runtime.service import build_agent
        from app.services.agent_runtime.persistence import make_run_config as _cfg
        from app.observability.langfuse_tracing import make_callback_handler
        from langgraph.types import Command

        run = env.run
        ctx = env.ctx
        thread = f"work:{run.run_id}:step:{step.id}" if attempt <= 1 else (
            f"work:{run.run_id}:step:{step.id}:attempt:{attempt}"
        )
        previous_step = ctx.work_step_id
        previous_contract = ctx.task_contract
        previous_review = ctx.completion_review
        previous_memory = ctx.memory_context
        previous_carried = dict(ctx.carried_artifacts or {})
        previous_expected = list(ctx.expected_artifacts or [])
        base_parts = list(run.final_text_parts)
        ctx.work_step_id = step.id
        # 步骤可以复用前面步骤已产出的交付物：把已完成步骤的产物摘要带入本步骤证据，
        # 避免“文件在步骤 1 已创建、步骤 2 只做校验”被误判为缺少交付文件。
        ctx.carried_artifacts = {
            ref.path: ref.sha256
            for other_id, other in (record.steps or {}).items()
            if other_id != step.id
            for ref in (other.artifact_refs or [])
            if ref.path and ref.sha256
        }
        # 本步骤声明的交付文件（即使由 shell 创建）也必须作为产物证据核验。
        ctx.expected_artifacts = _expected_artifacts(step, record)
        # 步骤执行前只注入该步骤所需的 Project Memory（任务书 §5.5 Work）
        if getattr(ctx, "memory_bundle", None) is not None:
            try:
                step_bundle = ctx.memory_bundle.for_member(
                    f"{step.title}\n{step.objective}", max_items=4,
                )
                ctx.memory_context = step_bundle.render(
                    token_budget=int(getattr(
                        settings, "LONG_TERM_MEMORY_TOKEN_BUDGET", 800) or 800),
                )
            except Exception:  # noqa: BLE001 记忆分发失败不阻断步骤
                logger.warning("Work 步骤记忆分发失败 step=%s", step.id, exc_info=True)
        # 步骤级验收由编排层确定性完成；步骤内部不再挂 Run 级 CompletionMiddleware，
        # 避免把整体 TaskContract 的返工循环带进单一步骤。
        ctx.task_contract = None
        ctx.completion_review = None
        step_text = ""
        try:
            agent = build_agent(
                ctx, env.policy, env.bus, env.provider, env.model_config,
                env.tool_specs, checkpointer=env.checkpointer, store=env.store,
            )
            config = _cfg(thread, run.run_id, env.user_id)
            callbacks: list[Any] = [ModelUsageCallback(ctx)]
            lf_handler = make_callback_handler(run.run_id)
            if lf_handler is not None:
                callbacks.append(lf_handler)
            config["callbacks"] = callbacks
            config["recursion_limit"] = max(
                ctx.budget.max_steps, ctx.budget.max_model_calls, 100, 1
            ) * 16 + 40

            state = await agent.aget_state(config)
            step_messages = build_step_messages(step, record, env)
            if state.interrupts and resume:
                payload: Any = Command(resume=resume)
                run.final_text_parts = [await load_step_text(run.run_id, step.id)]
            elif state.interrupts:
                # 恢复检查已把 Run 放回待审批；这里不自动重放
                return WorkStepOutcome(
                    step_id=step.id, status="waiting_approval", paused=True,
                    summary="步骤等待人工审批", checkpoint_ref=thread,
                )
            elif state.values or state.next:
                payload = None
                run.final_text_parts = [await load_step_text(run.run_id, step.id)]
            else:
                run.final_text_parts = []
                skills: dict[str, Any] = {}
                try:
                    from app.core.database import AsyncSessionLocal

                    async with AsyncSessionLocal() as db:
                        skills = await env.service._skill_files(db, run.agent_id)
                except Exception:  # noqa: BLE001 技能装载失败不阻断步骤
                    logger.warning("步骤 %s 技能装载失败（忽略）", step.id, exc_info=True)
                payload = {
                    "messages": messages_to_langchain(step_messages, namespace=thread),
                    "todos": [],
                    **skills,
                }

            await env.service._consume_stream(agent, payload, config, ctx, run, env.bus)
            if run.status in (STATUS_WAITING_APPROVAL, STATUS_WAITING_INPUT):
                await env.bus.flush_deltas()
                return WorkStepOutcome(
                    step_id=step.id, status="waiting_approval", paused=True,
                    summary="步骤等待审批或补充输入", checkpoint_ref=thread,
                )
            step_text = "".join(run.final_text_parts)
            evidence, artifacts, external = await _collect_evidence(ctx)
            try:
                verification = verify_deep_step(
                    step=step, env=env, final_text=step_text,
                    evidence=evidence, external_handled=external,
                )
            except Exception as exc:  # noqa: BLE001 验证器异常不得默认通过
                logger.warning("步骤 %s 验收计算失败：%s", step.id, exc, exc_info=True)
                verification = unavailable_verification(
                    f"步骤验收器异常：{type(exc).__name__}: {str(exc)[:300]}"
                )
            artifact_refs = [
                WorkArtifactRef(
                    path=str(item.get("path") or ""),
                    name=str(item.get("name") or ""),
                    size=int(item.get("size") or 0),
                    sha256=str(item.get("sha256") or ""),
                )
                for item in artifacts if item.get("path")
            ]
            artifact_refs.extend(await collect_step_artifacts(run.run_id, step.id))
            verification.artifact_refs = artifact_refs
            status = step_status_for(verification.status)
            error_code = {
                "completed": "",
                "partial": "step_verification_partial",
                "unverified": "step_verification_unavailable",
            }.get(status, "step_verification_failed")
            return WorkStepOutcome(
                step_id=step.id,
                status=status,
                summary=summarize_outcome(step, verification, artifact_refs),
                final_text=step_text[:60_000],
                artifact_refs=artifact_refs,
                evidence_refs=verification.evidence_refs,
                verification=verification,
                error_code=error_code,
                retryable=verification.repairable and status in {"failed", "partial"},
                checkpoint_ref=thread,
            )
        except asyncio.CancelledError:
            raise
        except asyncio.TimeoutError:
            raise
        except (RunLeaseLost, PersistenceError):
            raise
        except (BudgetExceededError, ToolPolicyError) as exc:
            logger.info("步骤 %s 被预算/策略终止: %s", step.id, exc)
            return WorkStepOutcome(
                step_id=step.id, status="failed",
                summary=f"步骤被预算或安全策略终止：{str(exc)[:300]}",
                verification=failed_verification(
                    "step_execution_blocked", f"步骤被预算或安全策略终止：{str(exc)[:300]}",
                ),
                error_code="budget_exceeded" if isinstance(exc, BudgetExceededError) else "policy_rejected",
                retryable=False, checkpoint_ref=thread,
            )
        except Exception as exc:  # noqa: BLE001 步骤失败不丢弃已完成步骤
            # 模型 429 是可恢复暂停：必须上抛给 Run 主循环转成“保留进度，
            # 稍后回复继续”，不能当作普通步骤失败把整个计划判死。
            from app.services.agent_runtime.service._common import (
                _is_model_rate_limit_error,
            )

            if _is_model_rate_limit_error(exc):
                raise
            logger.warning("步骤 %s 执行失败: %s", step.id, exc, exc_info=True)
            return WorkStepOutcome(
                step_id=step.id, status="failed",
                summary=f"步骤执行失败：{type(exc).__name__}: {str(exc)[:300]}",
                verification=failed_verification(
                    "step_execution_error",
                    f"步骤执行失败：{type(exc).__name__}: {str(exc)[:300]}",
                    repairable=True,
                ),
                error_code="step_execution_error", retryable=True, checkpoint_ref=thread,
            )
        finally:
            step_text = step_text or "".join(run.final_text_parts)
            if step_text:
                env.step_outputs[step.id] = step_text
            run.final_text_parts = base_parts
            ctx.work_step_id = previous_step
            ctx.task_contract = previous_contract
            ctx.completion_review = previous_review
            ctx.memory_context = previous_memory
            ctx.carried_artifacts = previous_carried
            ctx.expected_artifacts = previous_expected
