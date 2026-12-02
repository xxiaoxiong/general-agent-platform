"""P2-02：Capability Registry 能力包解析与授权（fail-closed）。

运行：
    pytest backend/tests/test_capability_registry.py -q
"""
import pytest

from app.services.assistant.capability import (
    CAPABILITY_PACKS,
    CapabilityError,
    build_skill_sources,
    build_subagent_profiles,
    build_toolset,
    list_capabilities,
    resolve_capabilities,
    validate_capability_policy,
)


class TestCatalog:
    def test_eight_packs_registered(self):
        assert set(CAPABILITY_PACKS) == {
            "general", "web_research", "doc_processing",
            "data_analysis", "knowledge", "coding", "business_automation",
            "browser_automation",
        }

    def test_list_capabilities_fields(self):
        items = list_capabilities()
        assert len(items) == 8
        for item in items:
            for key in ("id", "version", "name", "description", "risk_level",
                        "default_enabled", "requires_hitl", "required_resources",
                        "policy_note", "model_requirements"):
                assert key in item, f"{item.get('id')} 缺少字段 {key}"
        general = next(i for i in items if i["id"] == "general")
        assert general["default_enabled"] is True


class TestResolve:
    def test_default_falls_back_to_general(self):
        resolved = resolve_capabilities(None, None)
        assert resolved.capability_ids == ["general"]
        assert "calculator" in resolved.tools and "datetime_now" in resolved.tools

    def test_unknown_capability_rejected(self):
        with pytest.raises(CapabilityError, match="未登记"):
            resolve_capabilities(["general", "hack_all"], None)

    def test_resource_capability_requires_binding(self):
        """data_analysis 必须绑定数据源；缺失即拒绝（不可静默降级）。"""
        with pytest.raises(CapabilityError, match="database_connection"):
            resolve_capabilities(["data_analysis"], None)
        resolved = resolve_capabilities(
            ["data_analysis"], {"database_connection": 3}
        )
        assert "db_query" in resolved.tools
        assert resolved.subagent_profiles == ["data-analyst"]

    def test_knowledge_requires_base(self):
        with pytest.raises(CapabilityError, match="knowledge_base"):
            resolve_capabilities(["knowledge"], {})
        resolved = resolve_capabilities(["knowledge"], {"knowledge_base": 5})
        assert "knowledge_search" in resolved.tools

    def test_merge_dedupes_and_aggregates_flags(self):
        resolved = resolve_capabilities(
            ["general", "web_research", "business_automation"],
            None,
        )
        assert resolved.tools.count("calculator") == 1, "合并工具必须去重"
        assert resolved.requires_hitl is True
        assert resolved.requires_network is True
        assert resolved.risk_level == "high"
        assert "researcher" in resolved.subagent_profiles

    def test_build_interfaces(self):
        resolved = resolve_capabilities(["web_research"], None)
        assert build_toolset(resolved) == resolved.tools
        assert build_skill_sources(resolved) == resolved.skill_sources
        assert build_subagent_profiles(resolved) == resolved.subagent_profiles


class TestPolicyValidation:
    def test_hitl_required_but_disabled_rejected(self):
        resolved = resolve_capabilities(["business_automation"], None)
        with pytest.raises(CapabilityError, match="HITL"):
            validate_capability_policy(resolved, enable_hitl=False)
        validate_capability_policy(resolved, enable_hitl=True)

    def test_network_required_but_disabled_rejected(self):
        resolved = resolve_capabilities(["web_research"], None)
        with pytest.raises(CapabilityError, match="网络"):
            validate_capability_policy(resolved, allow_network=False)

    def test_coding_rejected_when_sandbox_disabled(self):
        resolved = resolve_capabilities(["coding"], None)
        with pytest.raises(CapabilityError, match="沙箱"):
            validate_capability_policy(resolved, sandbox_mode="disabled")
        validate_capability_policy(resolved, sandbox_mode="restricted")


class TestRuntimeIntegration:
    def test_resolve_tool_specs_merges_capabilities(self):
        """service._resolve_tool_specs：能力包工具 + 显式工具去重合并。"""
        from app.services.agent_runtime.service import AgentRuntimeService

        specs = AgentRuntimeService._resolve_tool_specs(None, {
            "capability_ids": ["general", "web_research"],
            "tools": [{"name": "calculator", "enabled": True}, {"name": "weather", "enabled": False}],
        })
        names = [s["name"] for s in specs]
        assert "web_search" in names and "calculator" in names
        assert names.count("calculator") == 1
        assert "weather" not in names, "显式禁用的工具不得进入工具面"

    def test_legacy_agents_without_capabilities_keep_explicit_tools(self):
        from app.services.agent_runtime.service import AgentRuntimeService

        specs = AgentRuntimeService._resolve_tool_specs(None, {"tools": ["calculator"]})
        assert [s["name"] for s in specs] == ["calculator"]

    def test_web_enabled_false_narrows_web_retrieval_tools(self):
        """联网检索开关（web_enabled=false）：网络检索工具整体收窄禁用。"""
        from app.services.agent_runtime.service import AgentRuntimeService

        specs = AgentRuntimeService._resolve_tool_specs(None, {
            "tools": ["web_search", "fetch_webpage", "http_get", "calculator"],
            "web_enabled": False,
        })
        assert [s["name"] for s in specs] == ["calculator"]

        # 已配置网络检索工具时不重复添加（其余只读检索工具按开关补齐）
        specs = AgentRuntimeService._resolve_tool_specs(None, {
            "tools": ["web_search", "calculator"], "web_enabled": True,
        })
        names = [s["name"] for s in specs]
        assert "web_search" in names and "calculator" in names
        assert names.count("web_search") == 1

    def test_web_enabled_true_grants_readonly_retrieval_tools(self):
        """联网开关是用户级显式授权：未配置网络能力的 Agent 也要能用只读检索。"""
        from app.services.agent_runtime.service import AgentRuntimeService

        specs = AgentRuntimeService._resolve_tool_specs(None, {
            "capability_ids": ["general"], "tools": [], "web_enabled": True,
        })
        names = [s["name"] for s in specs]
        assert "web_search" in names and "fetch_webpage" in names
        assert "http_get" not in names, "只补只读检索，不补通用 HTTP 请求工具"

        # Agent 显式 enabled=False 的工具不补（Agent 级收窄优先）
        specs = AgentRuntimeService._resolve_tool_specs(None, {
            "tools": [{"name": "web_search", "enabled": False}], "web_enabled": True,
        })
        assert "web_search" not in [s["name"] for s in specs]

    def test_browser_required_narrows_web_search_substitutes(self):
        """用户明确要求内置浏览器时：保留 browser_search，收窄 web_search/fetch_webpage。"""
        from app.services.agent_runtime.service import AgentRuntimeService

        specs = AgentRuntimeService._resolve_tool_specs(None, {
            "browser_enabled": True,
            "_browser_required": True,
            "tools": ["web_search", "fetch_webpage", "calculator"],
            "web_enabled": True,
        })
        names = [s["name"] for s in specs]
        assert "browser_search" in names
        assert "web_search" not in names
        assert "fetch_webpage" not in names
        assert "calculator" in names

    def test_browser_required_pure_research_drops_sandbox_exec_tools(self):
        """纯浏览器检索不暴露沙箱执行：防止模型读项目旧报告并复用旧来源。"""
        from app.services.agent_runtime.service import AgentRuntimeService

        base = {
            "browser_enabled": True,
            "_browser_required": True,
            "sandbox_enabled": True,
            "tools": [],
            "web_enabled": True,
        }
        names = [s["name"] for s in AgentRuntimeService._resolve_tool_specs(None, base)]
        assert "browser_search" in names
        assert "execute_command" not in names
        assert "start_service" not in names

        # 用户明确要求文件交付时保留沙箱能力
        deliverable = {**base, "_deliverable": {"format": "md"}}
        names = [
            s["name"]
            for s in AgentRuntimeService._resolve_tool_specs(None, deliverable)
        ]
        assert "execute_command" in names

        # 项目工作区会话必须保留沙箱与预览工具（get_preview_url/start_service），
        # 否则模型无法打开自己的应用，只能去 browser_search 搜 localhost。
        project = {**base, "_project_id": 42}
        names = [s["name"] for s in AgentRuntimeService._resolve_tool_specs(None, project)]
        assert "execute_command" in names
        assert "start_service" in names
        assert "get_preview_url" in names
