# Persistent Computer Runtime 部署手册

## 1. 前置条件

- Docker Engine / Docker Desktop（第一阶段只支持 Docker）；
- Runner 容器挂载 `/var/run/docker.sock`（既有约束，未改变）；
- Backend 能访问 Runner Gateway（`SANDBOX_RUNNER_CONTROL_URL`）；
- 已构建并固定平台定制 Computer 镜像（官方镜像不满足安全基线，仅可用于 PoC 对照）。

## 2. 镜像准备

### 2.1 官方镜像（PoC / 内部测试）

```bash
docker pull ghcr.io/agent-infra/sandbox:1.11.0
docker image inspect ghcr.io/agent-infra/sandbox:1.11.0 \
  --format '{{.Id}} {{index .RepoDigests 0}}'
```

> 官方镜像只用于 PoC 对照与差距复现，**不得作为生产 `COMPUTER_IMAGE`**。
> 生产镜像与 Digest 见 §2.2；`validate_startup()` 会在启用 Computer 且缺少
> Digest 时拒绝启动。

### 2.2 平台定制镜像（生产唯一允许的形态）

官方 1.11.0 镜像**不满足平台安全基线**（PoC 实测只有 root + 无 CapDrop +
无 no-new-privileges + `seccomp=unconfined` 才能启动，见 `02-aio-poc-report.md`）。
生产必须使用 `sandbox/computer` 构建的定制镜像：

```text
sandbox/computer/
  Dockerfile               # 基于 AIO，构建期预创建 gem(1000)、预置可写目录、修正 root-only 初始化
  entrypoint.py            # 先启动 workspace-agent，再 exec 原始 /opt/gem/run.sh
  healthcheck.sh           # workspace-agent + AIO Daemon 双健康检查
  build.sh                 # 读取基础镜像 Entrypoint/CMD/User 并注入 Build Args
```

构建与本地验证（Windows 建议用 Git Bash 执行 `build.sh`，避免 PowerShell 剥离
JSON 引号）：

```bash
# 基础镜像必须与 PoC 相同的 Manifest（当前为
# sha256:9a597aaa3716aca2fd42a517ceedc41063e5ceedcef43eb68bf7c059c0128b7a）
./sandbox/computer/build.sh \
  ghcr.io/agent-infra/sandbox:1.11.0 \
  general-agent-platform/computer-sandbox:1.0.1

# 真实 hardened 复验（非 root + CapDrop=ALL + no-new-privileges + 默认 seccomp）
cd backend
python -m scripts.computer_poc \
  --image general-agent-platform/computer-sandbox:1.0.1 \
  --browser-no-sandbox \
  --volume gap-poc-workspace-custom-101 \
  --json-out ../docs/computer-runtime/poc-results-101.json \
  --report-out ../docs/computer-runtime/02c-custom-image-1.0.1.md
```

定制镜像对 AIO 1.11.0 做的最小适配（均以 PoC 失败日志为依据）：

1. 构建期创建 `gem(1000)`，运行期不再执行 `groupadd/useradd`；
2. `/opt/gem`、`/opt/aio`、`/var/lib/aio-sandbox`、`/var/lib/nginx`、
   `/var/log/nginx`、`/var/log/gem`、`/var/run/gem`、`/home/gem`、`/etc/browser/policies`
   预置为 gem 可写，避免运行期 root-only `chown`；
3. `gem.sh` 中 `chown root:*` / `chown nobody*` 与 `su - gem` 改为当前用户直接执行；
4. supervisord 主进程与 nginx program 的 `user=root` 改为 `ENV_USER`，
   `/etc/nginx/nginx.conf` 不再 `user www-data`；
5. `browser-supervisor.py` 在已是目标用户时跳过 `initgroups/setuid`，
   pid 文件不再 chown 到 root。

> 镜像当前为本地构建，`RepoDigests` 为空。**必须 push 到受信 Registry 并把
> Manifest Digest 写入 `COMPUTER_IMAGE_DIGEST` 后**才允许启用 Computer。
> 禁止仅用本地 Tag 作为生产引用。
>
> `1.0.0` 的容器 `HEALTHCHECK` 因 Windows CRLF 导致 `/usr/bin/env: bash\r`
> 持续 `unhealthy`；仓库 Dockerfile 已增加 LF 归一化并新增 `.gitattributes`，
> `1.0.1` 实测 `status=healthy 4.1s`（`02c-custom-image-1.0.1.md`）。生产构建
> 必须包含该修复。

### 2.3 宿主前置检查（Chromium 沙箱）

AIO 的非 root Chromium 依赖非特权 user namespace：

```bash
# 在目标 Docker 宿主执行；返回 0 表示可用
docker run --rm --security-opt no-new-privileges:true ubuntu:22.04 unshare -U true
```

- 返回 0：保持 `COMPUTER_BROWSER_NO_SANDBOX=false`，Chromium 使用自带命名空间沙箱；
- 返回非 0（本次 Docker Desktop 即如此，`privileged` 也不可用）：
  Chromium 无法创建命名空间沙箱。此时必须显式设置
  `COMPUTER_BROWSER_NO_SANDBOX=true` 并在验收记录中登记“浏览器进程沙箱降级”；
  容器级隔离（非 root / CapDrop / NNP / 默认 seccomp）仍然生效。

## 3. 配置项

```env
# 模板与总开关
SANDBOX_RUNTIME_TEMPLATE=workspace-basic      # 默认模板；切换 computer-* 前先完成 PoC
COMPUTER_RUNTIME_ENABLED=true                 # 数据面总开关（依赖 SANDBOX_ENABLED=true）

# 镜像与 Daemon
COMPUTER_IMAGE=general-agent-platform/computer-sandbox:1.0.1
COMPUTER_IMAGE_DIGEST=sha256:...
COMPUTER_REQUIRE_IMAGE_DIGEST=true
COMPUTER_AIO_PORT=8080
COMPUTER_AIO_API_KEY=                          # 留空=按 Runner Token 派生（推荐）
COMPUTER_BROWSER_NO_SANDBOX=false              # 宿主无 userns 时才允许设为 true（需登记降级）

# 资源与探测
COMPUTER_BROWSER_SHM_BYTES=1073741824
COMPUTER_FULL_SHM_BYTES=2147483648
COMPUTER_CAPABILITY_PROBE_INTERVAL=60

# 访问票据 / 控制权
COMPUTER_ACCESS_TICKET_TTL=120
COMPUTER_CONTROL_LEASE_SECONDS=180
```

操作顺序：

1. `SANDBOX_ENABLED=true` 且 `AGENT_SANDBOX_MODE=external`；
2. 配置 `SANDBOX_RUNNER_TOKEN`（≥16 位）；
3. 完成镜像发布与 Digest 固定，并在目标宿主复跑 hardened PoC（必须为
   `hardened` 档位、`容器非 root=pass`）；
4. 完成 §2.3 user namespace 检查，决定 `COMPUTER_BROWSER_NO_SANDBOX`；
5. 设置 `COMPUTER_RUNTIME_ENABLED=true`；
6. 将 `SANDBOX_RUNTIME_TEMPLATE` 切到 `computer-browser` 或 `computer-full`；
7. 重启 Backend 触发模板播种与 Reconciler 启动。

> Runner 会为 Computer 模板自动把 `/run` tmpfs 设为 `mode=1777`（AIO 非 root
> 需要创建 `/run/user/<uid>`）；普通模板仍为 `mode=755`。该差异由服务端生成，
> 不接受前端覆盖。

## 4. 数据库迁移

```bash
cd backend
python -m alembic upgrade head
```

新迁移：`b1c2d3e4f5a6_add_persistent_computer_runtime`。

回滚：

```bash
cd backend
python -m alembic downgrade 200e5a4725cf
```

开发环境由 `init_db()` 自动补新表；**已有表的新列必须执行迁移**。

## 5. 端口与网络

- 不映射 aiod / CDP / VNC / PTY 端口到宿主或公网；
- Sandbox 继续使用独立 bridge 网络 `gap-net-{sandbox_id}-g{generation}`；
- Runner 加入每个 Sandbox 网络并作为唯一网关；
- Backend → Runner Gateway → 容器 IP；用户 → Computer Access Gateway → Runner → 容器；
- 公网访问继续走既有 Egress / SSRF 策略；不得把整个 localhost 加入 bypass。

## 6. Volume

| Volume | 命名 | 挂载点 |
|---|---|---|
| Workspace | `gap-ws-{hash}` | `/workspace` |
| Browser Profile | `gap-bp-{hash}` | 模板 `security_profile.browser_profile_mount` |

Volume 由 Runner 幂等创建；删除 Sandbox 默认保留，只有 `purge_volume=true` 才清理。

## 7. 启动与验证

```bash
docker compose -f docker/docker-compose.yml --profile sandbox up -d
docker compose -f docker/docker-compose.yml logs -f backend sandbox-runner
```

验证：

1. `GET /api/v2/computer/workspaces/{id}` 返回模板、Generation、能力与控制权；
2. `POST /api/v2/computer/workspaces/{id}/probe` 返回 declared / available / healthy；
3. `POST /api/v2/computer/workspaces/{id}/commands` 返回真实命令结果；
4. `POST /api/v2/computer/workspaces/{id}/access-tickets` 只返回一次明文票据；
5. `POST /api/v2/computer/workspaces/{id}/control/takeover` 后 Agent 写操作被拒绝；
6. `GET /api/v2/computer/workspaces/{id}/terminal` 返回受控 `terminal_path`，
   用 `purpose=terminal` 票据打开终端并成功执行命令；
7. 空闲停止后 `POST /api/v2/computer/workspaces/{id}/wake` 能复用 Volume 启动，
   且旧 BrowserSession 被标记 `runtime_lost`；
8. 旧 `browser_service` 与 Preview Proxy 仍正常。

## 8. 升级

1. 先拉取新镜像并记录 Digest；
2. 更新模板 `version`（不要原地改旧版本）；
3. 灰度项目切换模板；
4. 观察 `computer.health_changed` / `computer.generation_changed` /
   `sandbox.reconcile_mismatch` 事件；
5. 稳定后再扩大范围。

## 9. 容量与资源

- Basic 模板不承担浏览器/桌面成本；
- `computer-browser` / `computer-full` 的 `/dev/shm`、内存与 PID 需按实测调整；
- 同一 Runner 的 CPU / 内存 / 磁盘预留继续由 Scheduler 记账；
- 建议为 Runner 配置 `SANDBOX_NETWORK_SUBNET_POOL`，避免地址池耗尽。
