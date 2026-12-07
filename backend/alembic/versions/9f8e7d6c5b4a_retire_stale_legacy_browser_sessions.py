"""退役旧架构/失效 Computer 上的活动浏览器会话。

全局 browser-service 下线后，存量 ``browser_sessions`` 中仍可能保留活动状态
（created/starting/ready/agent_running/user_takeover/waiting_approval）：
- ``sandbox_id IS NULL``：没有真实 Computer identity，旧服务也不存在；
- 绑定的 Sandbox 已停止/删除，或 Generation 与当前记录不一致。

这些会话必须显式失效，不能让 UI 或工具误以为仍可继续使用。

Revision ID: 9f8e7d6c5b4a
Revises: b1c2d3e4f5a6
"""
from alembic import op
import sqlalchemy as sa

revision = "9f8e7d6c5b4a"
down_revision = "b1c2d3e4f5a6"
branch_labels = None
depends_on = None

_ACTIVE = (
    "created", "starting", "ready", "agent_running",
    "user_takeover", "waiting_approval",
)


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if "browser_sessions" not in inspector.get_table_names():
        return
    placeholders = ", ".join(f"'{item}'" for item in _ACTIVE)
    op.execute(sa.text(
        "UPDATE browser_sessions SET status='interrupted', control_owner='none' "
        f"WHERE status IN ({placeholders}) AND ("
        "  sandbox_id IS NULL OR NOT EXISTS ("
        "    SELECT 1 FROM sandbox_instances s"
        "    WHERE s.id = browser_sessions.sandbox_id"
        "      AND s.observed_state = 'ready'"
        "      AND s.generation = browser_sessions.sandbox_generation"
        "  )"
        ")"
    ))


def downgrade() -> None:
    # 数据修复不可逆：旧会话已经失去运行环境，不能恢复为 active。
    pass
