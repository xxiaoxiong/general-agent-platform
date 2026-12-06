# Persistent Computer Runtime 回滚手册

> 原则：**新链路验收前不删除旧链路**。旧 Browser Service、Preview Proxy、
> Project Verifier 与 `workspace-basic` 模板始终保留。

## 1. 快速回滚（保留数据）

适用：Computer 数据面异常、镜像安全差距、性能不达标。

1. Backend 环境变量：

```env
COMPUTER_RUNTIME_ENABLED=false
SANDBOX_RUNTIME_TEMPLATE=workspace-basic
```

2. 重启 Backend（停止 Computer 能力探测与 Gateway 转发）；
3. 新建/重建的项目 Sandbox 使用 `workspace-basic`；
4. 旧 `browser_service` 仍按既有配置工作（`BROWSER_SERVICE_TOKEN` 不变）；
5. 前端 “电脑” 入口只显示未启用/不可用，不影响原浏览器与预览。

> 已存在的 `computer-*` Sandbox 不会自动改回 Basic；删除对应 Sandbox 或等待
> 空闲回收后，下次 Provision 按默认模板创建。

## 2. 会话与票据回滚

- 关闭 `COMPUTER_RUNTIME_ENABLED` 后，`/api/v2/computer/*` 返回
  `computer_runtime_disabled`；
- 旧 BrowserSession 继续使用原 `browser_service` 链路；
- `computer_access_tickets` 可保留，过期即失效；需要立即失效时：

```sql
UPDATE computer_access_tickets SET revoked_at = NOW() WHERE revoked_at IS NULL;
```

- Computer 控制租约：

```sql
UPDATE computer_control_leases
SET controller_type='none', controller_id=NULL, status='idle',
    expires_at=NULL, lease_token=lease_token+1;
```

## 3. 模板回滚

1. 不删除模板行，只把 `enabled=0` 或降低使用范围；
2. 已绑定的 Sandbox 保留原 `runtime_template_id/version`，便于追溯；
3. 需要回到旧镜像时，新增一个模板版本（`version+1`）指向旧 Digest，
   不要原地修改历史版本。

## 4. 数据库回滚

```bash
cd backend
python -m alembic downgrade 200e5a4725cf
```

会删除：

- `computer_run_bindings`
- `computer_access_tickets`
- `computer_control_leases`
- `sandbox_runtime_templates`
- `sandbox_instances` / `browser_sessions` 的新增列

注意：

- 回滚前先关闭 `COMPUTER_RUNTIME_ENABLED` 并停止 Reconciler；
- 回滚会丢失 Run-Computer 绑定与票据审计记录；
- Workspace / Browser Profile Volume 不受迁移回滚影响。

## 5. 镜像回滚

```env
COMPUTER_IMAGE=<旧镜像>
COMPUTER_IMAGE_DIGEST=sha256:<旧 Digest>
COMPUTER_BROWSER_NO_SANDBOX=<按旧宿主能力恢复>
```

或用 Compose 固定旧镜像 Tag；禁止使用浮动 Tag 回滚。
若回滚到官方 AIO 镜像，只能用于诊断，不得在 `COMPUTER_RUNTIME_ENABLED=true`
下承载生产（官方镜像会导致容器启动失败或被迫降低隔离等级）。

## 6. 清理

仅在确认无生产依赖后执行：

```bash
# 删除测试项目 Computer 容器与网络（由 Runner 正常生命周期完成）
# 不手工删除 gap-ws-* / gap-bp-* Volume，除非确认项目数据不再需要
docker volume ls | grep gap-bp-
```

`gap-bp-*` 是 Browser Profile Volume，删除会丢失登录态；必须经过项目管理员确认。

## 7. 验证回滚成功

1. `SANDBOX_ENABLED=true` + `AGENT_SANDBOX_MODE=external` 下项目会话可正常命令/文件；
2. 内置浏览器仍可创建会话与画面；
3. Preview / Project Verifier 正常；
4. `/api/v2/computer/*` 明确返回未启用，而不是 500；
5. 日志无 `computer` 相关后台异常。
