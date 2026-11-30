"""真实模型小规模对照探针（任务书 §9.3 / §13.6）。

使用数据库中的固定 Agent/模型配置，跑同一个长文档任务 N 次，用确定性约束
评分并输出 JSON。脚本只依赖基线版本也存在的 Runtime 入口，便于在改造前/
后两个提交上运行同一套任务：

    python -m scripts.real_model_probe --agent-id 6 --trials 3 \
        --json /tmp/real-before.json
    python -m scripts.real_model_probe --agent-id 6 --trials 3 \
        --task research --timeout 600 --json /tmp/research-before.json

注意：会创建真实 AgentRun 并调用已授权的大模型 API。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Any, Dict, List

from sqlalchemy import select

from app.core.database import AsyncSessionLocal
from app.models.agent import Agent, AgentRun, AgentSession
from app.services.agent_runtime import get_runtime_service
from app.services.agent_runtime.decision.preparer import prepare_execution

# 只输出探针结果，避免 ORM SQL 日志淹没指标
logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)
logging.getLogger("aiomysql").setLevel(logging.WARNING)
logging.disable(logging.INFO)

PROMPT = (
    "写一份不少于 1500 字的技术方案，主题：为企业内部知识库设计 RAG 检索方案。"
    "必须包含「架构」「数据流」「权限」「评估指标」「风险」五个章节，"
    "每章至少 3 个要点，最后给出 5 条落地检查清单。"
    "要求结构清晰、可直接执行，不要调用 task 子代理或联网工具，"
    "不要输出 TODO 或待补充内容。"
)
KEYWORDS = ["架构", "数据流", "权限", "评估", "风险", "检查清单"]

RESEARCH_PROMPT = (
    "调研 Qdrant 与 pgvector 在 2025 年的能力差异，写一份 800-1200 字的对比报告。"
    "要求：至少阅读并引用 3 个真实来源，每个关键结论后标注来源编号或链接；"
    "来源必须是工具实际检索到的页面，不要编造 URL；最后给出选型建议。"
)
RESEARCH_KEYWORDS = ["Qdrant", "pgvector", "性能", "扩展", "选型"]
_URL_RE = re.compile(r"https?://[^\s)\]<>\"']+")

SOFTWARE_PROMPT = (
    "从零实现一个可独立运行的 Python 任务管理库，交付完整可运行代码。"
    "要求：定义 TaskManager 类，实现 add_task（标题、优先级 1~3、截止日期）、"
    "remove_task（不存在时抛 KeyError）、list_tasks（优先级降序，同级稳定排序）；"
    "任务用 JSON 文件持久化；非法输入有异常处理；提供 add/list/remove 命令行入口。"
    "把完整模块代码、requirements.txt 内容和使用说明直接写在回答中，"
    "代码必须放在 ```python 代码块里，不要调用任何工具，"
    "不要输出 TODO 或待补充内容。"
)
# 必须命中续做识别规则（completion._CONTINUE_FILES），否则只是新任务
RECOVERY_PROMPT = "继续完成刚才的任务"
SOFTWARE_KEYWORDS = ["TaskManager", "add_task", "remove_task", "list_tasks", "requirements.txt"]

TEAM_PROMPT = (
    "团队协作任务：为「任务调度服务」交付三个可独立验证的模块——"
    "(1) Python 任务服务 task_service.py，含 create_task/list_tasks/cancel_task；"
    "(2) 内存缓存层，支持 TTL 与并发安全；(3) CLI 入口，支持 add/list/cancel。"
    "每个模块必须有单元测试。最终回答汇总模块清单、关键实现与测试结果，"
    "不要输出 TODO 或待补充内容。"
)
TEAM_KEYWORDS = ["task_service", "TTL", "CLI", "测试"]


def score_output(text: str, task: str = "long_doc") -> Dict[str, Any]:
    value = str(text or "")
    if task == "team":
        code_blocks = value.count("```") // 2
        checks = {
            "answer_present": bool(value.strip()),
            "minimum_chars": len(value) >= 1200,
            "code_blocks": code_blocks >= 3,
            "keywords": all(keyword in value for keyword in TEAM_KEYWORDS),
            "no_todo": "TODO" not in value and "待补充" not in value,
        }
        return {"passed": all(checks.values()), "checks": checks,
                "chars": len(value), "code_blocks": code_blocks}
    if task == "software":
        code_blocks = value.count("```") // 2
        checks = {
            "answer_present": bool(value.strip()),
            "minimum_chars": len(value) >= 1500,
            "code_blocks": code_blocks >= 2,
            "keywords": all(keyword in value for keyword in SOFTWARE_KEYWORDS),
            "exception_handling": bool(re.search(r"except\s+\w+", value)),
            "no_todo": "TODO" not in value and "待补充" not in value,
        }
        return {"passed": all(checks.values()), "checks": checks,
                "chars": len(value), "code_blocks": code_blocks}
    if task == "research":
        urls = sorted(set(_URL_RE.findall(value)))
        checks = {
            "answer_present": bool(value.strip()),
            "minimum_chars": len(value) >= 600,
            "source_urls": len(urls) >= 3,
            "keywords": all(keyword in value for keyword in RESEARCH_KEYWORDS),
            "no_todo": "TODO" not in value and "待补充" not in value,
        }
        return {"passed": all(checks.values()), "checks": checks,
                "chars": len(value), "source_urls": len(urls)}
    headings = sum(1 for line in value.splitlines() if line.strip().startswith("#"))
    checks = {
        "answer_present": bool(value.strip()),
        "minimum_chars": len(value) >= 1200,
        "headings": headings >= 5,
        "keywords": all(keyword in value for keyword in KEYWORDS),
        "no_todo": "TODO" not in value and "待补充" not in value,
    }
    return {"passed": all(checks.values()), "checks": checks,
            "chars": len(value), "headings": headings}


async def _agent_config(agent_id: int) -> tuple[Dict[str, Any], int]:
    async with AsyncSessionLocal() as db:
        agent = (await db.execute(select(Agent).where(Agent.id == agent_id))).scalar_one()
        return {
            "id": agent.id,
            "name": agent.name,
            "system_prompt": agent.system_prompt or "",
            "model_config_id": agent.model_config_id,
            "temperature": agent.temperature,
            "max_iterations": min(int(agent.max_iterations or 6), 6),
            "max_tokens": min(int(agent.max_tokens or 4096), 4096),
            "tools": list(agent.tools or []),
            "capability_ids": list(getattr(agent, "capability_ids", None) or []),
            "knowledge_base_id": agent.knowledge_base_id,
            "knowledge_base_ids": list(
                getattr(agent, "knowledge_base_ids", None)
                or ([agent.knowledge_base_id] if agent.knowledge_base_id else [])
            ),
            "database_connection_id": agent.database_connection_id,
            "memory_policy": {"use_memory_context": False},
        }, int(agent.owner_id or 1)


async def _drain(stream) -> None:
    async for event in stream:
        if isinstance(event, dict) and event.get("type") == "done":
            break


async def run_trial(config: Dict[str, Any], user_id: int, index: int,
                    task: str = "long_doc", timeout_s: int = 360) -> Dict[str, Any]:
    prompt = {
        "research": RESEARCH_PROMPT,
        "software": SOFTWARE_PROMPT,
        "team": TEAM_PROMPT,
    }.get(task, PROMPT)
    exec_ctx = (
        {"team_mode": True, "task_type": "general_chat", "reason": "多 Agent 协作交付"}
        if task == "team" else None
    )
    runtime = get_runtime_service()
    started = time.monotonic()
    run_id, session_id, stream = await runtime.start_run_with_session(
        agent_config=config,
        messages=[{"role": "user", "content": prompt}],
        user_id=user_id,
        session_id=None,
        endpoint="eval",
        user_message={"role": "user", "content": prompt},
        execution_context=exec_ctx,
        source="evaluation",
    )
    try:
        await asyncio.wait_for(_drain(stream), timeout=timeout_s)
    except asyncio.TimeoutError:
        try:
            await runtime.cancel_run(run_id, user_id)
        except Exception:  # noqa: BLE001 超时后尽力取消
            pass
    duration = round(time.monotonic() - started, 2)
    async with AsyncSessionLocal() as db:
        run = (await db.execute(select(AgentRun).where(AgentRun.id == run_id))).scalar_one()
        final_text = str(run.final_text or "")
        summary = run.summary if isinstance(run.summary, dict) else {}
        verification = summary.get("verification") if isinstance(
            summary.get("verification"), dict) else {}
        return {
            "trial": index + 1,
            "run_id": run_id,
            "status": run.status,
            "verification_status": verification.get("status") or "",
            "duration_s": duration,
            "tokens": int(run.budget_tokens or 0),
            "model_calls": int(run.budget_model_calls or 0),
            "tool_calls": int(run.budget_tool_calls or 0),
            **score_output(final_text, task),
        }


_TERMINAL = ("completed", "failed", "cancelled", "limit_exceeded", "needs_reconciliation")


async def _run_snapshot(run_id: str) -> AgentRun:
    async with AsyncSessionLocal() as db:
        return (await db.execute(
            select(AgentRun).where(AgentRun.id == run_id))).scalar_one()


async def _wait_terminal(run_id: str, timeout_s: int = 60) -> AgentRun:
    deadline = time.monotonic() + timeout_s
    run = await _run_snapshot(run_id)
    while run.status not in _TERMINAL and time.monotonic() < deadline:
        await asyncio.sleep(2)
        run = await _run_snapshot(run_id)
    return run


async def run_recovery_trial(config: Dict[str, Any], user_id: int, index: int,
                             timeout_s: int = 600,
                             interrupt_after: int = 45) -> Dict[str, Any]:
    """真实中断—续做：先取消在途 Run，再在同一 Session 发起“继续”。"""
    runtime = get_runtime_service()
    started = time.monotonic()
    run_id, session_id, stream = await runtime.start_run_with_session(
        agent_config=config,
        messages=[{"role": "user", "content": PROMPT}],
        user_id=user_id,
        session_id=None,
        endpoint="eval",
        user_message={"role": "user", "content": PROMPT},
        source="evaluation",
    )
    interrupted = False
    try:
        await asyncio.wait_for(_drain(stream), timeout=interrupt_after)
    except asyncio.TimeoutError:
        interrupted = True
        try:
            await runtime.cancel_run(run_id, user_id)
        except Exception:  # noqa: BLE001 尽力取消
            pass
    first = await _wait_terminal(run_id)

    # 与 API 相同的准备链路：解析“继续”并注入 completion_resume，
    # 否则直接 start_run 只是新任务，不能验证续做语义。
    async with AsyncSessionLocal() as db:
        session = await db.get(AgentSession, session_id)
        prepared = await prepare_execution(
            db,
            message=RECOVERY_PROMPT,
            history=list((session.messages if session else None) or []),
            route={"task_type": "general_chat"},
            user_id=user_id,
            agent_id=int(config["id"]),
            session_id=session_id,
        )
        resume_context = prepared.execution_context
    resume_id, _, resume_stream = await runtime.start_run_with_session(
        agent_config=config,
        messages=[{"role": "user", "content": RECOVERY_PROMPT}],
        user_id=user_id,
        session_id=session_id,
        endpoint="eval",
        user_message={"role": "user", "content": RECOVERY_PROMPT},
        execution_context=resume_context,
        source="evaluation",
    )
    try:
        await asyncio.wait_for(_drain(resume_stream), timeout=timeout_s)
    except asyncio.TimeoutError:
        try:
            await runtime.cancel_run(resume_id, user_id)
        except Exception:  # noqa: BLE001 尽力取消
            pass
    second = await _wait_terminal(resume_id)
    duration = round(time.monotonic() - started, 2)
    summary = second.summary if isinstance(second.summary, dict) else {}
    verification = summary.get("verification") if isinstance(
        summary.get("verification"), dict) else {}
    return {
        "trial": index + 1,
        "run_id": run_id,
        "resume_run_id": resume_id,
        "interrupted": interrupted,
        "first_status": first.status,
        "status": second.status,
        "verification_status": verification.get("status") or "",
        "duration_s": duration,
        "tokens": int(first.budget_tokens or 0) + int(second.budget_tokens or 0),
        "model_calls": int(first.budget_model_calls or 0) + int(second.budget_model_calls or 0),
        "tool_calls": int(first.budget_tool_calls or 0) + int(second.budget_tool_calls or 0),
        **score_output(str(second.final_text or ""), "long_doc"),
    }


async def main_async(args) -> Dict[str, Any]:
    config, user_id = await _agent_config(args.agent_id)
    if args.task == "research":
        config["tools"] = ["web_search", "fetch_webpage"]
        config["max_iterations"] = max(8, int(config.get("max_iterations") or 0))
    trials: List[Dict[str, Any]] = []
    for index in range(max(1, args.trials)):
        if args.task == "recovery":
            trials.append(await run_recovery_trial(
                config, user_id, index, timeout_s=args.timeout,
                interrupt_after=args.interrupt_after))
        else:
            trials.append(await run_trial(
                config, user_id, index, task=args.task, timeout_s=args.timeout))
    expected = len(trials)
    passed = sum(1 for item in trials if item["passed"])
    completed = sum(1 for item in trials if item["status"] == "completed")
    false_completions = sum(
        1 for item in trials if item["status"] == "completed" and not item["passed"])
    return {
        "schema_version": "real-model-probe/v1",
        "task": args.task,
        "agent_id": args.agent_id,
        "model_config_id": config.get("model_config_id"),
        "timeout_s": args.timeout,
        "interrupt_after_s": args.interrupt_after if args.task == "recovery" else None,
        "trials": expected,
        "task_success": passed,
        "task_success_rate": round(passed / expected, 4) if expected else None,
        "completed_runs": completed,
        "false_completions": false_completions,
        "false_completion_rate": (
            round(false_completions / completed, 4) if completed else None
        ),
        "avg_tokens": round(sum(item["tokens"] for item in trials) / expected, 2)
        if expected else None,
        "total_tokens": sum(item["tokens"] for item in trials),
        "avg_duration_s": round(sum(item["duration_s"] for item in trials) / expected, 2)
        if expected else None,
        "details": trials,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="真实模型小规模对照探针")
    parser.add_argument("--agent-id", type=int, default=6)
    parser.add_argument("--trials", type=int, default=3)
    parser.add_argument("--task",
                        choices=("long_doc", "research", "software", "recovery", "team"),
                        default="long_doc",
                        help="固定任务：长文档 / 联网研究 / 软件交付 / 中断续做 / 多 Agent")
    parser.add_argument("--timeout", type=int, default=360, help="单次 Run 上限（秒）")
    parser.add_argument("--interrupt-after", type=int, default=45,
                        help="recovery 任务首次 Run 的中断时间（秒）")
    parser.add_argument("--json", default="")
    args = parser.parse_args()
    metrics = asyncio.run(main_async(args))
    print(json.dumps(metrics, ensure_ascii=False, indent=2), flush=True)
    if args.json:
        Path(args.json).write_text(
            json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")
    # Runtime 可能留下后台协程/连接清理任务；探针完成指标后直接退出，避免卡住
    os._exit(0)


if __name__ == "__main__":
    raise SystemExit(main())
