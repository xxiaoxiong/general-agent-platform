"""P0-04 部署安全：生产环境默认凭据拒绝启动。

运行：
    pytest backend/tests/test_deploy_security.py -q
"""
import pytest

from app.core.config import Settings


def _prod_settings(**overrides) -> Settings:
    base = dict(
        APP_ENV="production",
        AGENT_CHECKPOINT_DSN="sqlite:///./data/agent_checkpoints.db",
        SECRET_KEY="a" * 64,
        ADMIN_PASSWORD="S3cure-Initial-Pass!",
        # 最终生产默认 Computer-only：补齐合法 Computer 配置，隔离凭据规则。
        COMPUTER_RUNTIME_ENABLED=True,
        SANDBOX_ENABLED=True,
        SANDBOX_RUNTIME_TEMPLATE="computer-browser",
        SANDBOX_RUNNER_TOKEN="test-runner-token-123456",
        SANDBOX_EGRESS_PROXY_ENABLED=True,
        COMPUTER_IMAGE=f"general-agent-platform/computer-sandbox@sha256:{'a' * 64}",
        COMPUTER_IMAGE_DIGEST=f"sha256:{'a' * 64}",
    )
    base.update(overrides)
    return Settings(**base)


class TestProductionSecrets:
    def test_default_secret_key_rejected(self):
        with pytest.raises(RuntimeError, match="SECRET_KEY"):
            _prod_settings(SECRET_KEY="change-me-in-production-min-32-chars-long!!").validate_startup()

    def test_short_secret_key_rejected(self):
        with pytest.raises(RuntimeError, match="SECRET_KEY"):
            _prod_settings(SECRET_KEY="short-key").validate_startup()

    def test_default_admin_password_rejected(self):
        with pytest.raises(RuntimeError, match="ADMIN_PASSWORD"):
            _prod_settings(ADMIN_PASSWORD="Admin@123456").validate_startup()

    def test_weak_admin_password_rejected(self):
        with pytest.raises(RuntimeError, match="ADMIN_PASSWORD"):
            _prod_settings(ADMIN_PASSWORD="password").validate_startup()

    def test_strong_secrets_accepted(self):
        _prod_settings().validate_startup()  # 不抛异常即通过

    def test_development_allows_defaults(self):
        """开发环境不受生产凭据校验影响（默认配置保持可用）"""
        Settings(APP_ENV="development").validate_startup()


class TestProductionComputerOnly:
    """P7：生产环境拒绝旧执行架构组合，只允许 Computer-only。"""

    def test_computer_runtime_cannot_be_disabled(self):
        with pytest.raises(RuntimeError, match="禁止关闭 Computer Runtime"):
            _prod_settings(COMPUTER_RUNTIME_ENABLED=False).validate_startup()

    def test_workspace_basic_template_rejected(self):
        with pytest.raises(RuntimeError, match="workspace-basic"):
            _prod_settings(SANDBOX_RUNTIME_TEMPLATE="workspace-basic").validate_startup()

    def test_chromium_no_sandbox_rejected(self):
        with pytest.raises(RuntimeError, match="COMPUTER_BROWSER_NO_SANDBOX"):
            _prod_settings(COMPUTER_BROWSER_NO_SANDBOX=True).validate_startup()

    def test_floating_computer_image_rejected(self):
        with pytest.raises(RuntimeError, match="固定镜像 Digest"):
            _prod_settings(
                COMPUTER_IMAGE="general-agent-platform/computer-sandbox:2.4.0",
                COMPUTER_IMAGE_DIGEST="",
            ).validate_startup()

    def test_egress_proxy_required(self):
        with pytest.raises(RuntimeError, match="统一出口代理"):
            _prod_settings(SANDBOX_EGRESS_PROXY_ENABLED=False).validate_startup()
