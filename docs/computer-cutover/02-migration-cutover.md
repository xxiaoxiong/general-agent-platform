# 02 存量迁移、发布切换与回滚

## 1. 默认配置切换

| 配置 | 新默认 | 说明 |
| --- | --- | --- |
| `COMPUTER_RUNTIME_ENABLED` | `true` | 生产校验拒绝关闭 |
| `SANDBOX_RUNTIME_TEMPLATE` | `computer-browser` | 生产校验拒绝 `workspace-basic` |
| `COMPUTER_IMAGE` | `127.0.0.1:5000/general-agent-platform/computer-sandbox@sha256:cd8d37bd...1fbee` | 2.4.0，已推送本地 Registry |
| `COMPUTER_BROWSER_CDP_URL` | `http://127.0.0.1:9222` | 容器内回环 |
| `COMPUTER_BROWSER_PORT` | `9300` | 仅 Runner Gateway 可达 |
| `COMPUTER_REQUIRE_IMAGE_DIGEST` | `true` | 固定 `@sha256:`，禁止浮动 Tag |
| `COMPUTER_BROWSER_NO_SANDBOX` | `false` | Chromium 命名空间沙箱启用 |
| `COMPUTER_SECCOMP_PROFILE` | 空 | Runner 内固定加载 `app/sandbox_runner/seccomp.json` |
| `SANDBOX_EGRESS_PROXY_ENABLED` | `true` | Sandbox 网络 internal，唯一公网出口 |
| `SANDBOX_EGRESS_PROXY_HOSTNAME` | `gap-egress-proxy` | Runner 在 Sandbox 网络的别名 |
| `SANDBOX_RUNTIME_TEMPLATE` 版本 | `computer-browser v2` | 含 desktop/vnc/computer_use；`workspace-basic` enabled=false |

`docker/.env` 最终实际值：

```dotenv
SANDBOX_RUNTIME_TEMPLATE=computer-browser
COMPUTER_RUNTIME_ENABLED=true
COMPUTER_IMAGE=127.0.0.1:5000/general-agent-platform/computer-sandbox@sha256:cd8d37bdd8afc56e471e5c6397469f8bbedced2d53bae91dd88342154611fbee
COMPUTER_IMAGE_DIGEST=sha256:cd8d37bdd8afc56e471e5c6397469f8bbedced2d53bae91dd88342154611fbee
COMPUTER_REQUIRE_IMAGE_DIGEST=true
COMPUTER_BROWSER_NO_SANDBOX=false
COMPUTER_SECCOMP_PROFILE=
```

> 2.1.0 起 Chromium 不再使用 `--no-sandbox`。Runner 注入自定义 seccomp
> （删除默认 `clone3` ERRNO 规则并在首位放行 `clone/clone3/unshare/setns`），
> 主容器 CapDrop=ALL，浏览器模板仅补 `SYS_CHROOT` + no-new-privileges。

## 2. Compose 切换

已从 `docker/docker-compose.yml` 删除：

- `browser-service` 服务及其 healthcheck；
- `browser_api`、`browser_preview` 网络；
- Backend 的 `BROWSER_SERVICE_URL` 依赖；
- `docker/browser-service.Dockerfile` 不再被默认 Compose 引用。

验证：

```powershell
docker compose --env-file docker/.env -f docker/docker-compose.yml config --services
# 输出不再包含 browser-service
```

最终实际服务：`backend / frontend / mysql / redis / qdrant / searxng / checkpoint_pg /
preview-proxy / knowledge-worker / asr / project_verifier`；
`sandbox-runner` 属于 `sandbox` profile（`docker compose --profile sandbox up -d`
启动，Compose 中 `container_name=ai_plat_sandbox_runner`），因此默认
`config --services` 不列出它是预期行为。

## 3. 镜像与模板迁移

1. 构建并推送（最终发布为 2.4.0；历史 2.0.0–2.3.0 仍以 Digest 保留）：
   ```bash
   docker/build-computer.sh general-agent-platform/computer-sandbox:2.4.0
   docker tag general-agent-platform/computer-sandbox:2.4.0 \
     127.0.0.1:5000/general-agent-platform/computer-sandbox:2.4.0
   docker push 127.0.0.1:5000/general-agent-platform/computer-sandbox:2.4.0
   ```
   说明：2.0.0–2.4.0 均已同时推送到 `general-agent-platform/computer-sandbox`，
   Digest 与旧 `gap/` 仓库名一致；旧仓库名保留用于历史回滚。
   Registry 容器建议命名 `general-agent-platform-registry`，并打标签
   `platform.product=general-agent-platform`、`platform.component=registry`；
   当前已有 `gap_registry` 不重建，下一次部署按此命名。
   平台自建镜像统一为 `general-agent-platform/<service>:${APP_IMAGE_TAG}`
   （backend / frontend / knowledge-worker / preview-proxy / sandbox-runner /
   project-verifier / asr）；历史证据保留采集时的旧镜像名。
2. `ensure_default_templates()` 启动时把仍是官方 AIO 默认镜像的
   `computer-browser / computer-full` 前移到 `COMPUTER_IMAGE`，不覆盖管理员手改值；
   回滚/升级时由运维显式同步 `sandbox_runtime_templates` 的 image 与 digest。
3. `computer-browser v2` 新增 desktop/vnc/computer_use；`workspace-basic` 播种为
   `enabled=false`，已有历史行保留用于解析旧 Sandbox。
4. 已有 `workspace-basic` 代际不会被复用为 Computer；需要新 Provision 生成新 Generation。
5. 存量 Volume 由 Runner 在创建新容器前一次性 `chown -R 1000:1000`，把旧
   workspace-sandbox 的 uid 10001 文件迁移到 Computer 用户 gem(1000)。
6. Browser Profile Volume 跨 Generation 复用时，entrypoint 清理旧容器的
   Chromium `SingletonLock/SingletonCookie/SingletonSocket`，否则 Chromium 会以
   “profile 被另一台电脑使用”拒绝启动。
7. 网络迁移：新建/重建 Generation 后使用 `internal` 网络 + `gap-egress-proxy`；
   存量活动 Sandbox 需要一次 delete + provision。
8. 服务代际重绑：`service_manager` 在 stop/restart 时解析最新 ready Sandbox
   并回写 `workspace_services.sandbox_id`；新容器没有旧进程时按注册命令首次启动。

## 3.1 本轮实际升级与回滚记录

```text
项目 72 / Workspace 70：
  Sandbox 106 g2（2.0.0）
  → 132 g4（2.0.0 + seccomp / 服务代际修复）
  → 134 g5（2.1.0：移除 Backend 本机 Chromium 回退）
  → 136 g6（2.2.0：帧采集时间元数据）
  → backend/runner 2.2.1（空闲回收识别活动 BrowserSession / 访问票据）
  → 163 g7（2.3.0：会话级 TTL 传递，长任务/长期观察不被 30 分钟默认 TTL 回收）
  → backend/runner/frontend 2.4.0（最新帧中继 + 前端质量上报 + 五档自适应）
  → 164 g8（2.4.0：画面流自适应；Workspace 文件哈希保留）
  → 最终 backend/runner 2.4.0 重建（迁移 9f8e；修复 Runner 重启后
    `gap-egress-proxy` 别名丢失，重启后自动恢复）
每次换代：旧容器删除、旧票据撤销、活动 BrowserSession interrupted、
Workspace 文件哈希保留（goal-e11-report.md = ade02c20...397639；
e06-once.txt 仍为 1 行）。g7 容器已停止并删除，卷保留供 g8 复用。

回滚演练：
  134 g5（2.1.0）运行中 → 切 2.0.0 发布包并重建 backend/runner
  → Workspace 104 上创建 2.0.0 Sandbox 135 g2（Chrome --no-sandbox，CDP 200）
  → 恢复 2.1.0 发布包（69.1 s）→ 前向升级 2.2.0 / g6。
```

## 4. 发布顺序（本机实际执行）

1. 构建 `general-agent-platform/computer-sandbox:2.4.0` 并推送本地 Registry，记录 RepoDigest。
2. 更新 `docker/.env` 的 `COMPUTER_IMAGE / COMPUTER_IMAGE_DIGEST`，
   同步 `sandbox_runtime_templates`（`computer-browser / computer-full`）。
3. 用当前 `backend/app` 重建 backend / runner / frontend 镜像，标记 `:2.4.0` 与 `:latest`。
4. `docker compose up -d --no-deps --force-recreate backend sandbox-runner`。
5. 对存量项目 Provision 新 Sandbox；确认 `observed_state=ready`。
6. 验证安全基线（CapAdd/CapDrop/seccomp/Chrome 无 `--no-sandbox`/CDP 200）。
7. 重启 WorkspaceService；确认 18080/18081/18100 healthy 且文件哈希一致。
8. 打开浏览器会话与终端，确认 `sandbox_id / generation / container_id` 一致，
   前端帧率/帧龄/点击/终端/断线恢复达到验收值。

## 5. 回滚

- 仅允许发布级回滚：恢复旧版本 backend/runner 镜像、旧 `COMPUTER_IMAGE` 与
  兼容数据备份；不得通过业务开关自动降级或路由回旧运行时。
- 回滚包：`:rollback-2.0.0`、`:2.1.0`，以及 2.0.0 / 2.1.0 / 2.2.0 / 2.3.0
  Computer Digest（2.4.0 为当前发布，可随时按标签/ Digest 前向或回退）；
  数据库备份 `docker/backups/gap-rollback-20261206.sql`
  （238,022,365 B，SHA-256 `DAB72868...FA0D2D`）；Workspace 文件哈希清单。
- 回滚步骤（已演练）：
  1. 确认无活动 Run，冻结写入；
  2. 切 `COMPUTER_IMAGE=2.0.0 digest` + `COMPUTER_BROWSER_NO_SANDBOX=true`；
  3. 以 `:rollback-2.0.0` 重建 backend/runner；
  4. `/api/health`、admin 登录、既有 Sandbox 管理、2.0.0 新 Sandbox 浏览器验证；
  5. 恢复新发布镜像与 `COMPUTER_BROWSER_NO_SANDBOX=false`，重建并复验。
- 数据：回滚演练时 `alembic current = b1c2d3e4f5a6`；本轮最终新增
  `9f8e7d6c5b4a`（仅数据修复：把未绑定 Computer、或所绑 Sandbox 非 ready /
  代际不一致的活动旧会话置为 `interrupted`，结构不变），最终 head 为 `9f8e7d6c5b4a`。
  Workspace Volume 不删除；旧 BrowserSession 因 Generation 变化标记失效。
  数据库备份只用于灾难恢复，不作为常规回滚步骤。
- 迁移可逆性：真实 MySQL 8 上 `test_migration_mysql.py` 3 passed
  （head → d7e8f9a0b1c2 → head）；修复了 4 处 MySQL 外键依赖索引导致的
  downgrade 1553 缺陷（含本轮 `b1c2d3e4f5a6`），证据
  `evidence/migration-mysql-real.json`。
- 实测：回滚 115.9 s（含 2.0.0 Sandbox 创建与浏览器验证），恢复 69.1 s。
- 回滚包不进入新版常态运行链路；默认 Compose 只使用 2.4.0 Digest。

## 6. 迁移后的生产检查清单

- [x] 默认 Compose 不含 `browser-service`
- [x] Backend 不再要求 `BROWSER_SERVICE_URL/TOKEN`
- [x] 全局浏览器客户端分支、独立启动入口与旧 Dockerfile 已删除
- [x] Backend 本机 Chromium 启动回退已删除
- [x] 项目服务预览浏览器 API 也已切到 Computer
- [x] 浏览器会话可追踪到具体 `sandbox_id / generation / container_id`
- [x] 浏览器下载与 Shell 看到同一文件与同一 SHA-256
- [x] 浏览器上传直接选择 Workspace 原文件
- [x] 同 Generation 容器重建的 BrowserSession 失效（`runtime_lost`）
- [x] 非项目会话：自动挂接用户默认项目并绑定 Computer（无匿名临时容器）
- [x] 存量 legacy Workspace 升级与文件哈希保留
- [x] 统一出口代理 + internal 网络
- [x] 终端/桌面 Gateway WebSocket（Nginx Upgrade）
- [x] 定制镜像 push 受信 Registry 并固定 digest
- [x] Chromium 沙箱 + seccomp + CapDrop + no-new-privileges 实测通过
- [x] 发布级回滚演练（2.0.0 → 2.1.0 → 2.2.0）
- [x] 空闲回收识别活动 BrowserSession / ComputerAccessTicket（2.2.1）
- [x] BrowserSession TTL 按 DB TTL 传递（2.3.0）
- [x] 2 h 长稳（2.3.0/g7：120 采样、0 失败）
- [x] 真实链路弱网 2 Mbps / 50 ms（2.4.0/g8：31.27 FPS、点击 P95 216.5 ms）
- [x] 清洁容器全量回归：1573 passed / 2 failed（顺序型 20 s 超时，隔离复跑
      2 passed）/ 13 skipped；新增 5 个生产配置拒绝用例与 Egress 别名恢复用例通过；
      新增用例之前的同一代码为 1570 passed / 13 skipped / 0 failed
- [ ] 8 h 长任务 + 空闲唤醒混合长稳（2.4.0/g8 运行至 6 h 19 min、354 采样、
      0 失败后按用户要求提前结束；未达 8 h，不计 PASS，见 04 §2.5）
