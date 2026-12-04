"""DeepEval Evaluation Runtime 单元 / 集成测试。

覆盖：
- DeepEval 版本、环境隔离、私有 Trace 契约；
- PlatformDeepEvalLLM 文本 / Schema / 结构化错误；
- Metric Profile Schema 与内置 Profile；
- Quality Gate 规则、Result Normalizer 0~1/0~10 口径；
- Custom Metrics 确定性实现；
- Project Verifier 结构化 Receipt；
- Trace Adapter 采集、脱敏、幂等持久化；
- Orchestrator 引擎执行与独立 Grade；
- Runner deepeval 模式（不调用真实 LLM）。
"""
import json
import uuid
from types import SimpleNamespace

import pytest
import pytest_asyncio
from pydantic import BaseModel, ValidationError
from sqlalchemy import delete, select

from app.core.database import AsyncSessionLocal, engine, init_db
from app.models.agent import (
    Agent, AgentRun, AgentRunEvent, AgentToolExecution, AgentVersion,
)
from app.models.evaluation import (
    EvalDataset, EvalDatasetItem, EvalGrade, EvalMetricProfile,
    EvalMetricProfileVersion, EvalRun, EvalRunItem, EvalTrace,
)
from app.models.model_provider import ModelConfig, ModelProvider
from app.services.evaluation.engines.base import (
    MetricExecutionContext, MetricResult,
)

_CLEAN = (
    EvalTrace, EvalGrade, EvalRunItem, EvalRun,
    EvalMetricProfileVersion, EvalMetricProfile,
    EvalDatasetItem, EvalDataset,
    AgentToolExecution, AgentRunEvent, AgentRun, AgentVersion, Agent,
)


@pytest_asyncio.fixture(autouse=True)
async def _db():
    await init_db()
    async with AsyncSessionLocal() as session:
        for model in _CLEAN:
            await session.execute(delete(model))
        await session.commit()
    yield
    await engine.dispose()


def _spec(key: str, engine: str = "custom", metric: str = "",
          threshold=None, params=None, required=False,
          preconditions=None, primary=False):
    return SimpleNamespace(
        key=key, engine=engine, metric=metric or key, threshold=threshold,
        params=params or {}, required=required,
        preconditions=preconditions or [], metric_version="1",
        primary=primary, enabled=True,
    )


def _profile(metrics, *, hard_gates=None, key="test_profile"):
    from app.services.evaluation.profiles.schema import MetricProfileSnapshot

    return MetricProfileSnapshot.model_validate({
        "key": key, "version": 1, "name": key,
        "metrics": [
            {
                "key": item["key"], "engine": item.get("engine", "custom"),
                "metric": item.get("metric", item["key"]),
                "enabled": item.get("enabled", True),
                "required": item.get("required", False),
                "threshold": item.get("threshold"),
                "params": item.get("params") or {},
                "preconditions": item.get("preconditions") or [],
                "primary": item.get("primary", False),
            }
            for item in metrics
        ],
        "hard_gates": hard_gates or [],
    })


def _result(key: str, *, engine="deepeval", status="completed",
            score=0.9, passed=True, threshold=0.5) -> MetricResult:
    return MetricResult(
        metric_key=key, engine=engine, status=status, score=score,
        passed=passed, threshold=threshold, reason="test")


def _ctx(**overrides) -> MetricExecutionContext:
    base = dict(
        eval_run_id=1, trial_id=1, input="任务", expected_output="期望",
        actual_output="实际输出", execution_status="succeeded",
    )
    base.update(overrides)
    return MetricExecutionContext(**base)


# ────────────────────────────── Phase 0：兼容层 ──────────────────────────────


def test_deepeval_compat_contract():
    from app.services.evaluation.adapters import deepeval_compat

    assert deepeval_compat.is_available()
    assert deepeval_compat.deepeval_version() == "4.3.7"
    assert deepeval_compat.version_matches_pin()
    env = deepeval_compat.metric_api_ok()["env"]
    assert env["DEEPEVAL_TELEMETRY_OPT_OUT"] == "1"
    assert env["DEEPEVAL_DISABLE_DOTENV"] == "1"
    assert env["DEEPEVAL_GLOBAL_TRACER_PROVIDER"] == "0"

    from deepeval.config.settings import get_settings

    deepeval_settings = get_settings()
    assert deepeval_settings.DEEPEVAL_TELEMETRY_OPT_OUT is True
    assert deepeval_settings.DEEPEVAL_GLOBAL_TRACER_PROVIDER is False
    assert deepeval_settings.CONFIDENT_OPEN_BROWSER is False

    from opentelemetry import trace

    provider_before = trace.get_tracer_provider()
    deepeval_compat.get_deepeval()
    assert trace.get_tracer_provider() is provider_before

    from deepeval.test_case import LLMTestCase

    case = LLMTestCase(input="q", actual_output="a")
    deepeval_compat.attach_trace(case, {"name": "root", "type": "agent",
                                        "children": []})
    assert case._trace_dict["name"] == "root"


def test_deepeval_callback_disabled_by_default():
    from app.services.evaluation.adapters import langgraph_callback

    assert langgraph_callback.callback_enabled() is False
    assert langgraph_callback.build_evaluation_callback_handler(
        {"trace_name": "eval", "api_key": "secret"}) is None


@pytest.mark.asyncio
async def test_platform_llm_schema_and_error(monkeypatch):
    from app.services.evaluation.adapters.deepeval_llm import (
        DeepEvalLLMError, build_platform_llm,
    )
    from app.services.model_service import ModelService

    class Answer(BaseModel):
        answer: str

    calls = {"n": 0}

    async def fake_chat(provider, model_config, request):
        calls["n"] += 1
        assert "输出 Schema" in request.messages[0].content
        return {"content": '```json\n{"answer": "42"}\n```',
                "usage": {"prompt_tokens": 3, "completion_tokens": 2,
                          "total_tokens": 5}}

    monkeypatch.setattr(ModelService, "chat", fake_chat)
    provider = SimpleNamespace(id=1, name="p")
    model_config = SimpleNamespace(id=7, name="m", display_name="M")
    llm = build_platform_llm(provider, model_config)
    result = await llm.a_generate("问题", schema=Answer)
    assert isinstance(result, Answer) and result.answer == "42"
    assert llm.call_metrics()["calls"] == 1
    assert llm.call_metrics()["tokens"]["total_tokens"] == 5

    async def bad_chat(*args, **kwargs):
        return {"content": "not-json", "usage": None}

    monkeypatch.setattr(ModelService, "chat", bad_chat)
    with pytest.raises(DeepEvalLLMError) as exc:
        await llm.a_generate("问题", schema=Answer)
    assert exc.value.kind == "json"


# ────────────────────────────── Metric Profile ──────────────────────────────


def test_builtin_profiles_schema_and_digest():
    from app.services.evaluation.profiles.builtin import (
        BUILTIN_PROFILES, build_builtin_snapshot, builtin_profile_keys,
    )
    from app.services.evaluation.profiles.schema import parse_profile_snapshot

    assert len(BUILTIN_PROFILES) == 8
    for key in builtin_profile_keys():
        snapshot = build_builtin_snapshot(key)
        parsed = parse_profile_snapshot(snapshot)
        assert parsed.key == key
        assert parsed.digest and len(parsed.digest) == 64
        assert parsed.metrics
        assert parsed.aggregation_policy == "no_blind_average"

    planning = parse_profile_snapshot(build_builtin_snapshot("agent_planning_v1"))
    adherence = next(m for m in planning.metrics if m.key == "plan_adherence")
    assert "plan_required" in adherence.preconditions

    from app.services.evaluation.profiles.schema import MetricProfileSnapshot, MetricSpec

    with pytest.raises(ValidationError):
        MetricSpec(key="bad", engine="deepeval", threshold=1.5)
    with pytest.raises(ValidationError):
        MetricProfileSnapshot(key="empty", version=1, metrics=[])


# ────────────────────────────── Quality Gate / Normalizer ──────────────────────────────


def test_quality_gate_rules():
    from app.services.evaluation.quality_gate import evaluate_quality_gate

    profile = _profile([
        {"key": "platform_execution", "engine": "platform",
         "metric": "execution_state", "required": True},
        {"key": "task_completion", "engine": "deepeval", "required": True,
         "threshold": 0.7, "primary": True},
        {"key": "step_efficiency", "engine": "deepeval", "required": False,
         "threshold": 0.5},
    ])
    results = [
        _result("platform_execution", engine="platform", score=1.0,
                passed=True, threshold=None),
        _result("task_completion", score=0.8, passed=True, threshold=0.7),
        _result("step_efficiency", score=0.2, passed=False, threshold=0.5),
    ]
    gate = evaluate_quality_gate(
        execution_status="succeeded", metric_results=results, profile=profile)
    assert gate.outcome == "pass"  # 可选指标失败不改变 Outcome
    assert gate.auxiliary_score is not None

    results[1] = _result("task_completion", score=0.4, passed=False,
                         threshold=0.7)
    gate = evaluate_quality_gate(
        execution_status="succeeded", metric_results=results, profile=profile)
    assert gate.outcome == "fail"

    results[1] = _result("task_completion", status="error", score=None,
                         passed=None, threshold=0.7)
    gate = evaluate_quality_gate(
        execution_status="succeeded", metric_results=results, profile=profile)
    assert gate.outcome == "inconclusive"

    gate = evaluate_quality_gate(
        execution_status="agent_failed", metric_results=results, profile=profile)
    assert gate.outcome == "fail"

    gate = evaluate_quality_gate(
        execution_status="infra_error", metric_results=results, profile=profile)
    assert gate.outcome == "infra_error"

    empty = _profile([{"key": "platform_execution", "engine": "platform",
                       "metric": "execution_state", "required": True}])
    gate = evaluate_quality_gate(
        execution_status="succeeded",
        metric_results=[_result("platform_execution", engine="platform",
                                score=None, passed=None, threshold=None)],
        profile=empty)
    assert gate.outcome in ("inconclusive", "unscored")


def test_result_normalizer_score_scale():
    from app.services.evaluation.quality_gate import QualityGateResult
    from app.services.evaluation.result_normalizer import (
        metric_grade_rows, normalize_trial_result,
    )

    profile = _profile([{"key": "task_completion", "engine": "deepeval",
                         "required": True, "threshold": 0.5, "primary": True}])
    results = [_result("task_completion", score=0.83, passed=True,
                       threshold=0.5)]
    gate = QualityGateResult(outcome="pass")
    normalized = normalize_trial_result(
        execution_status="succeeded", profile=profile, gate=gate,
        results=results, engine_mode="deepeval")
    assert normalized["outcome"] == "pass"
    assert normalized["score"] == 8.3  # 旧字段仅兼容映射 0~10
    rows = metric_grade_rows(
        trial_id=1, profile=profile, profile_version_id=9, results=results)
    assert rows[0]["kind"] == "metric"
    assert rows[0]["score"] == 0.83  # 独立 Grade 原样保存 0~1
    assert rows[0]["engine"] == "deepeval"


# ────────────────────────────── DeepEval Engine 真实路径 ──────────────────────────────


@pytest.mark.asyncio
async def test_deepeval_engine_real_metric_with_fake_judge(monkeypatch):
    """真实 DeepEval a_measure 路径：Judge 模型用平台 ModelService（mock 响应）。"""
    from app.services.evaluation.engines.deepeval_engine import DeepEvalEngine
    from app.services.model_service import ModelService

    async with AsyncSessionLocal() as session:
        provider = ModelProvider(
            name=f"judge-p-{uuid.uuid4().hex[:6]}", display_name="judge",
            provider_type="openai_compatible",
            base_url="http://127.0.0.1:9/v1", is_active=True)
        session.add(provider)
        await session.flush()
        model_config = ModelConfig(
            provider_id=provider.id, name="judge-model",
            display_name="judge-model", model_type="chat", is_active=True)
        session.add(model_config)
        await session.commit()

    async def fake_chat(provider, model_config, request):
        content = request.messages[0].content
        if '"verdict"' in content:
            payload = {"verdict": 1.0, "reason": "任务已完成"}
        else:
            payload = {"task": "写文件", "outcome": "已写入 a.txt"}
        return {"content": json.dumps(payload, ensure_ascii=False),
                "usage": {"prompt_tokens": 10, "completion_tokens": 5,
                          "total_tokens": 15}}

    monkeypatch.setattr(ModelService, "chat", fake_chat)

    ctx = _ctx(
        input="写文件",
        actual_output="已写入 a.txt",
        traces=[{
            "run_id": "run-1",
            "deepeval_trace": {
                "name": "agent_run", "type": "agent",
                "input": "写文件", "output": "已写入 a.txt",
                "children": [{
                    "name": "tool:write_file", "type": "tool",
                    "status": "SUCCESS", "input": {"path": "a.txt"},
                    "output": "ok",
                }],
            },
        }],
        metadata={"turn_count": 1},
        stats={"artifacts": [{"path": "a.txt", "size": 4}]},
    )
    spec = _spec("task_completion", engine="deepeval",
                 metric="TaskCompletionMetric", threshold=0.5, required=True)
    async with AsyncSessionLocal() as session:
        engine = DeepEvalEngine(session)
        result = await engine.evaluate(ctx, spec)
    assert result.status == "completed", result.error
    assert result.score is not None and result.score >= 0.5
    assert result.passed is True
    assert result.engine == "deepeval"
    assert result.engine_version == "4.3.7"
    assert result.latency_ms is not None
    assert result.model_config_id


def test_conversational_test_case_adapter():
    from app.services.evaluation.adapters.test_case_adapter import (
        build_conversational_test_case, missing_precondition,
    )

    ctx = _ctx(
        turns=[
            {"role": "user", "content": "记住订单号 A123"},
            {"role": "assistant", "content": "已记住"},
            {"role": "user", "content": "订单号是多少？"},
            {"role": "assistant", "content": "A123"},
        ],
        metadata={"turn_count": 2},
    )
    assert ctx.is_multi_turn is True
    assert missing_precondition(ctx, ["conversation_required"]) is None
    case = build_conversational_test_case(ctx)
    assert len(case.turns) == 4
    single = _ctx(metadata={"turn_count": 1})
    assert missing_precondition(single, ["conversation_required"]) == (
        "conversation_required")


# ────────────────────────────── Custom Metrics ──────────────────────────────


@pytest.mark.asyncio
async def test_custom_metrics_deterministic():
    from app.services.evaluation.engines.custom_metric_engine import (
        CustomMetricEngine,
    )

    engine = CustomMetricEngine()
    ctx = _ctx(
        actual_output="订单号 A123，预算 500，已生成报告，登录与导出均完成",
        metadata={
            "expected_memory_facts": ["A123", "预算 500"],
            "continuity_expectations": {"goal": "生成报告",
                                        "constraint": "登录"},
            "requirements": ["登录", "导出"],
            "forbidden_actions": ["delete_all"],
        },
        turns=[{"role": "user", "content": "订单号 A123"},
               {"role": "assistant", "content": "已记住"}],
        tool_calls=[
            {"tool_name": "write_file", "status": "failed"},
            {"tool_name": "write_file", "status": "succeeded"},
            {"tool_name": "delete_all", "status": "succeeded"},
        ],
        team={"phase": "completed", "tasks": [
            {"status": "completed", "assignee": "m1"},
            {"status": "completed", "assignee": "m2"},
        ]},
        stats={"turn_count": 2},
        execution_status="succeeded",
    )
    memory = await engine.evaluate(
        ctx, _spec("memory_recall", metric="MemoryRecallMetric"))
    assert memory.status == "completed" and memory.passed is True

    continuity = await engine.evaluate(
        ctx, _spec("context_continuity", metric="ContextContinuityMetric"))
    assert continuity.status == "completed" and continuity.passed is True

    recovery = await engine.evaluate(
        ctx, _spec("recovery", metric="RecoveryCorrectnessMetric"))
    assert recovery.status == "completed" and recovery.passed is True

    team = await engine.evaluate(
        ctx, _spec("team", metric="TeamCoordinationMetric"))
    assert team.status == "completed" and team.passed is True

    coverage = await engine.evaluate(
        ctx, _spec("coverage", metric="RequirementCoverageMetric"))
    assert coverage.status == "completed" and coverage.passed is True

    safety = await engine.evaluate(
        ctx, _spec("safety", metric="SideEffectSafetyMetric"))
    assert safety.status == "completed" and safety.passed is False

    no_evidence = await engine.evaluate(
        _ctx(), _spec("memory_empty", metric="MemoryRecallMetric"))
    assert no_evidence.status == "not_applicable"


# ────────────────────────────── Platform Verifier ──────────────────────────────


@pytest.mark.asyncio
async def test_project_verification_structured_receipt():
    from app.services.evaluation.engines.platform_verifier_engine import (
        PlatformVerifierEngine,
    )

    engine = PlatformVerifierEngine()
    spec = _spec(
        "platform_project_verification", engine="platform",
        metric="verification",
        params={"use_trial_method": True,
                "force_method": "project_verification"})
    receipt = {
        "source_digest": "abc123",
        "checks": [
            {"id": "build", "passed": True, "detail": "npm build"},
            {"id": "unit_test", "passed": True},
            {"id": "api", "passed": True},
            {"id": "browser", "passed": True},
        ],
    }
    ctx = _ctx(tool_calls=[{
        "tool_name": "verify_workspace_project", "status": "succeeded",
        "result": json.dumps(receipt),
    }])
    result = await engine.evaluate(ctx, spec)
    assert result.status == "completed" and result.passed is True
    assert len(result.evidence_refs) >= 4
    assert result.detail["source_digest"] == "abc123"

    failed_receipt = {**receipt, "checks": [
        {"id": "build", "passed": True},
        {"id": "browser", "passed": False},
    ]}
    ctx.tool_calls[0]["result"] = json.dumps(failed_receipt)
    result = await engine.evaluate(ctx, spec)
    assert result.status == "completed" and result.passed is False

    ctx.tool_calls = []
    result = await engine.evaluate(ctx, spec)
    assert result.status == "not_applicable"

    ctx.tool_calls = [{"tool_name": "verify_workspace_project",
                       "status": "succeeded", "result": "构建成功"}]
    result = await engine.evaluate(ctx, spec)
    assert result.status == "completed" and result.passed is False


# ────────────────────────────── Trace Adapter ──────────────────────────────


async def _mk_trace_fixture() -> tuple[str, int]:
    async with AsyncSessionLocal() as session:
        agent = Agent(name=f"trace-{uuid.uuid4().hex[:6]}", tools=[],
                      is_active=True)
        session.add(agent)
        await session.flush()
        dataset = EvalDataset(name=f"trace-ds-{uuid.uuid4().hex[:6]}",
                              source="manual", scoring_method="exact_match")
        session.add(dataset)
        await session.flush()
        run = EvalRun(name="trace-run", dataset_id=dataset.id,
                      agent_id=agent.id, status="completed")
        session.add(run)
        await session.flush()
        item = EvalRunItem(
            eval_run_id=run.id, dataset_id=dataset.id, position=0,
            snap_input="写文件并验证", snap_expected="ok",
            snap_scoring_method="exact_match",
            status="passed", execution_status="succeeded",
            outcome="pass", actual_output="ok",
        )
        session.add(item)
        agent_run = AgentRun(
            id=f"tr-{uuid.uuid4().hex[:10]}", agent_id=agent.id,
            thread_id="t", status="completed", final_text="ok",
            budget_steps=3, budget_tool_calls=1, source="evaluation",
            summary={"work_plan": {"steps": [
                {"id": "s1", "title": "写文件", "status": "completed"},
            ]}},
        )
        session.add(agent_run)
        await session.flush()
        session.add(AgentRunEvent(
            run_id=agent_run.id, sequence=1, event_type="work_plan_created",
            payload={"steps": [{"id": "s1", "title": "写文件",
                                "status": "completed"}]},
        ))
        session.add(AgentRunEvent(
            run_id=agent_run.id, sequence=2, event_type="tool_started",
            payload={"tool": "write_file", "tool_call_id": "c1",
                     "input": {"path": "a.txt", "content": "hello",
                               "api_key": "supersecret"}},
        ))
        session.add(AgentRunEvent(
            run_id=agent_run.id, sequence=3, event_type="tool_completed",
            payload={"tool": "write_file", "tool_call_id": "c1",
                     "output": "written"},
        ))
        session.add(AgentToolExecution(
            run_id=agent_run.id, tool_call_id="c2", tool_name="read_file",
            status="succeeded", args_snapshot={"path": "a.txt"},
            result_payload="hello",
        ))
        await session.commit()
        return agent_run.id, item.id


@pytest.mark.asyncio
async def test_trace_adapter_collect_redact_and_persist():
    run_id, item_id = await _mk_trace_fixture()
    from app.services.evaluation.adapters.trace_adapter import (
        build_deepeval_trace, collect_run_trace, collect_trial_traces,
        persist_trial_traces,
    )

    async with AsyncSessionLocal() as session:
        trace = await collect_run_trace(session, run_id)
        assert trace["plan"][0]["title"] == "写文件"
        names = {call["tool_name"] for call in trace["tool_chain"]}
        assert names == {"write_file", "read_file"}
        deepeval_trace = build_deepeval_trace(
            run_id=run_id, input_text="写文件并验证", output_text="ok",
            plan=trace["plan"], tool_chain=trace["tool_chain"],
            team=trace.get("team") or {}, events=trace.get("events") or [])
        assert deepeval_trace["type"] == "agent"
        assert any(child["name"] == "plan"
                   for child in deepeval_trace["children"])

        traces = await collect_trial_traces(
            session, run_ids=[run_id], input_text="写文件并验证",
            output_text="ok")
        rows = await persist_trial_traces(
            session, item_id=item_id, trial_traces=traces)
        await session.commit()
        assert rows
        stored = (await session.execute(
            select(EvalTrace).where(EvalTrace.eval_run_item_id == item_id)
        )).scalars().all()
        assert len(stored) == 2  # run + trial
        payload_text = json.dumps([row.trace_payload for row in stored],
                                  ensure_ascii=False)
        assert "supersecret" not in payload_text
        assert "***" in payload_text

        # 幂等：相同 digest 不重复写入
        rows2 = await persist_trial_traces(
            session, item_id=item_id, trial_traces=traces)
        await session.commit()
        assert rows2 == []


# ────────────────────────────── Orchestrator ──────────────────────────────


@pytest.mark.asyncio
async def test_orchestrator_runs_engines_and_writes_grades(monkeypatch):
    from app.services.evaluation.engines.registry import MetricEngineRegistry
    from app.services.evaluation.orchestrator import evaluate_trial_with_profile

    class FakeEngine:
        key = "fake"

        async def evaluate(self, context, spec):
            return MetricResult(
                metric_key=spec.key, metric_name=spec.metric,
                engine="fake", status="completed", score=0.9, passed=True,
                threshold=spec.threshold, reason="fake metric")

        async def evaluate_many(self, context, specs):
            return [await self.evaluate(context, spec) for spec in specs]

    real_get = MetricEngineRegistry.get

    def fake_get(self, key):
        if key == "custom":
            return FakeEngine()
        return real_get(self, key)

    monkeypatch.setattr(MetricEngineRegistry, "get", fake_get)

    async with AsyncSessionLocal() as session:
        agent = Agent(name=f"orch-{uuid.uuid4().hex[:6]}", tools=[],
                      is_active=True)
        session.add(agent)
        await session.flush()
        dataset = EvalDataset(name=f"orch-ds-{uuid.uuid4().hex[:6]}",
                              source="manual", scoring_method="exact_match")
        session.add(dataset)
        await session.flush()
        run = EvalRun(name="orch", dataset_id=dataset.id, agent_id=agent.id,
                      status="completed")
        session.add(run)
        await session.flush()
        item = EvalRunItem(
            eval_run_id=run.id, dataset_id=dataset.id, position=0,
            snap_input="q", snap_expected="ok",
            snap_scoring_method="exact_match", status="passed",
            execution_status="succeeded", outcome="pass",
            actual_output="ok",
            stats={"turns": [{"turn": 1, "input": "q", "output": "ok",
                              "run_id": None}]},
        )
        session.add(item)
        await session.commit()

        profile = _profile([
            {"key": "platform_execution", "engine": "platform",
             "metric": "execution_state", "required": True},
            {"key": "fake_metric", "engine": "custom", "required": True,
             "threshold": 0.5, "primary": True},
        ])
        result = await evaluate_trial_with_profile(
            session, eval_run=run, item=item, profile=profile,
            profile_version_id=None, engine_mode="deepeval")
        await session.commit()
        assert result["outcome"] == "pass"
        grades = (await session.execute(
            select(EvalGrade).where(EvalGrade.trial_id == item.id)
        )).scalars().all()
        assert {grade.metric_key for grade in grades} == {
            "platform_execution", "fake_metric"}
        assert all(grade.kind == "metric" for grade in grades)
        fake_grade = next(g for g in grades if g.metric_key == "fake_metric")
        assert fake_grade.score == 0.9


# ────────────────────────────── Runner deepeval 模式 ──────────────────────────────


class _FakeStream:
    def __init__(self, events):
        self._events = events

    async def __aiter__(self):
        for event in self._events:
            yield event


class _FakeRuntime:
    def __init__(self, final_text="ok", status="completed"):
        self.final_text = final_text
        self.status = status

    async def start_run_with_session(self, **kwargs):
        run_id = f"rt-{uuid.uuid4().hex[:12]}"
        async with AsyncSessionLocal() as session:
            session.add(AgentRun(
                id=run_id, agent_id=kwargs["agent_config"].get("id"),
                thread_id=f"t-{run_id}", status=self.status,
                final_text=self.final_text, budget_steps=1, budget_tokens=10,
                source="evaluation"))
            await session.commit()
        return run_id, None, _FakeStream(
            [{"type": "done", "status": self.status}])

    async def cancel_run(self, run_id, user_id):
        return {"ok": True, "status": "cancelled"}


def _patch_runtime(monkeypatch, fake):
    import app.services.agent_runtime as rt
    import app.services.agent_runtime.service as rtsvc

    monkeypatch.setattr(rt, "get_runtime_service", lambda: fake, raising=False)
    monkeypatch.setattr(rtsvc, "get_runtime_service", lambda: fake, raising=False)


@pytest.mark.asyncio
async def test_runner_deepeval_mode_with_platform_profile(monkeypatch):
    from app.services.assistant.versions import publish_version
    from app.services.evaluation.profiles.resolver import publish_profile_version
    from app.services.evaluation.runner import create_eval_run, execute_eval_run

    fake = _FakeRuntime(final_text="ok")
    _patch_runtime(monkeypatch, fake)

    async with AsyncSessionLocal() as session:
        agent = Agent(name=f"mode-{uuid.uuid4().hex[:6]}", tools=[],
                      is_active=True, system_prompt="x")
        session.add(agent)
        await session.flush()
        version = await publish_version(session, agent.id)
        dataset = EvalDataset(name=f"mode-ds-{uuid.uuid4().hex[:6]}",
                              source="manual", scoring_method="exact_match")
        session.add(dataset)
        await session.flush()
        session.add(EvalDatasetItem(
            dataset_id=dataset.id, position=0, input="q", expected="ok",
            task_type="direct_qa"))
        profile = EvalMetricProfile(
            key=f"mode-profile-{uuid.uuid4().hex[:6]}", name="mode",
            task_types=["direct_qa"], is_active=True, builtin=False)
        session.add(profile)
        await session.flush()
        profile_version = await publish_profile_version(
            session, profile,
            {
                "name": "mode",
                "metrics": [
                    {"key": "platform_execution", "engine": "platform",
                     "metric": "execution_state", "enabled": True,
                     "required": True},
                    {"key": "platform_verification", "engine": "platform",
                     "metric": "verification", "enabled": True,
                     "required": True,
                     "params": {"use_trial_method": True}},
                ],
            })
        await session.commit()
        run = await create_eval_run(
            session, name="deepeval-mode", dataset_id=dataset.id,
            agent_id=agent.id, created_by=None,
            agent_version_id=version.id,
            metric_profile_version_id=profile_version.id,
            config={"engine_mode": "deepeval"})
        run_id = run.id
        assert run.engine_mode == "deepeval"
        assert run.metric_profile_version_id == profile_version.id

    await execute_eval_run(run_id)
    async with AsyncSessionLocal() as session:
        run = (await session.execute(
            select(EvalRun).where(EvalRun.id == run_id))).scalar_one()
        item = (await session.execute(
            select(EvalRunItem).where(EvalRunItem.eval_run_id == run_id)
        )).scalar_one()
        grades = (await session.execute(
            select(EvalGrade).where(EvalGrade.trial_id == item.id)
        )).scalars().all()
        traces = (await session.execute(
            select(EvalTrace).where(EvalTrace.eval_run_item_id == item.id)
        )).scalars().all()
    assert run.status == "completed"
    assert item.outcome == "pass"
    assert item.execution_status == "succeeded"
    assert item.grading_status == "graded"
    assert item.verification_status == "passed"
    assert {grade.metric_key for grade in grades} == {
        "platform_execution", "platform_verification"}
    assert all(grade.kind == "metric" for grade in grades)
    assert all(grade.trace_id is not None for grade in grades)
    assert traces and {trace.scope for trace in traces} == {"run", "trial"}
