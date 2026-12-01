"""Work Orchestrator / 复杂度路由的 Browser 执行域（不新建执行引擎）。"""
from __future__ import annotations

from app.services.work_orchestrator.complexity import is_composite
from app.services.work_orchestrator.graph import _ADAPTERS
from app.services.work_orchestrator.registry import (
    _REGISTRY, ExecutorRegistry, engine_for_profile,
)
from app.services.work_orchestrator.schemas import WorkStep


def test_browser_executor_profile_is_registered_and_maps_to_deep_agent():
    step = WorkStep(
        id="browse", title="打开网站并读取", objective="打开网站获取信息",
        executor_profile="browser_automation",
    )
    assert step.executor_profile == "browser_automation"
    assert engine_for_profile("browser_automation") == "deep_agent"


def test_browser_alias_is_normalized():
    step = WorkStep(
        id="browse2", title="打开网页", objective="读取网页",
        executor_profile="browser",
    )
    assert step.executor_profile == "browser_automation"


def test_browser_profile_requires_browser_tools():
    registry = ExecutorRegistry(tool_names={"calculator"})
    assert registry.resolve("browser_automation").allowed is False
    registry = ExecutorRegistry(tool_names={"browser_open", "browser_snapshot"})
    assert registry.resolve("browser_automation").allowed is True


def test_research_profile_accepts_browser_tools_when_web_tools_are_narrowed():
    """用户明确用内置浏览器时 web_search 被收窄，research 仍可用 browser_* 执行。"""
    registry = ExecutorRegistry(
        tool_names={"browser_search", "browser_open"}, web_enabled=True,
    )
    assert registry.resolve("research").allowed is True
    # 即使联网开关关闭，只要浏览器工具可用，研究步骤依然可执行
    registry = ExecutorRegistry(tool_names={"browser_search"}, web_enabled=False)
    assert registry.resolve("research").allowed is True
    # 没有任何检索工具时仍拒绝
    registry = ExecutorRegistry(tool_names={"calculator"}, web_enabled=True)
    assert registry.resolve("research").allowed is False


def test_browser_plus_document_is_composite():
    verdict = is_composite(
        message="打开网站查询价格，然后把结果整理成一份 Word 报告",
    )
    assert verdict.composite is True
    assert "browser_automation" in verdict.domains


def test_single_browser_task_is_not_forced_into_plan():
    verdict = is_composite(message="帮我打开这个网站看看首页内容")
    assert verdict.composite is False


def test_every_registered_profile_has_graph_adapter():
    """registry 允许的 profile 必须在编排图 adapter 表中有实现，避免 KeyError。"""
    assert set(_REGISTRY) <= set(_ADAPTERS)
