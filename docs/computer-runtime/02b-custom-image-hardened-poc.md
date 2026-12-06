# AIO Computer PoC 验证报告（Phase 0）

> 生成时间：2026-12-04T06:56:17+00:00  
> 说明：本报告所有数字均来自本次真实容器运行与 API 测量；未执行项单独标注，不以架构推断替代测试证据。
>
> **后续修正：** `1.0.0` 的 `HEALTHCHECK` 因脚本 CRLF 在 Docker 中持续
> `unhealthy`；Dockerfile 已增加 LF 归一化，`1.0.1` 复验 `status=healthy 4.1s`，
> 见 `02c-custom-image-1.0.1.md`。本报告其余功能/安全结论仍适用于 `1.0.1`。

## 1. 镜像信息

| 项 | 值 |
|---|---|
| Image | `gap/computer-sandbox:1.0.0` |
| Image ID | `sha256:4d52fdb5c1303d31910a9ac0b845c6740573e5d5b2db5c7583e508b3403d8134` |
| RepoDigests | `N/A` |
| Architecture / OS | amd64 / linux |
| Size | 8788180695 bytes |
| Config.User | `1000:1000` |
| Entrypoint | `["python3", "/opt/gap/entrypoint.py"]` |
| Cmd | `[]` |
| ExposedPorts | `19999/tcp, 8080/tcp` |

## 2. 运行安全档位

- 实际启动档位：`hardened`
- read-only rootfs：`False`
- seccomp=unconfined：`False`
- CapDrop=ALL：`True`
- no-new-privileges：`True`
- 运行用户：`1000:1000`
- 启动结果：`True` 

> 若最终档位为 `official_docker_default` 或 `official_seccomp_unconfined`，
> 说明被测镜像无法在平台安全基线下运行，属于安全差距，必须调整镜像或运行方式，
> 不得直接降低生产隔离等级。本报告实际档位为 `hardened`，该提示不适用。

## 3. 功能与安全检查

| 检查项 | 状态 | 证据 | 说明 |
|---|---|---|---|
| 启动档位 hardened_readonly | fail | container exited<br>2026-12-04 14:55:28,477 INFO run: starting trusted init stage<br>2026-12-04 14:55:28,484 INFO gem_init: starting trusted browser supervisor<br>2026-12-04 14:55:28,486 INFO gem_init: browser supervisor started pid=20<br>2026-12-04 14:55:28,487 INFO run: starting runtime stage<br>2026-12-04 14:55:28,492 INFO Starting AIO Sandbox runtime stage...<br>2026-12-04 14:55:28,494 TIMING [entrypoint_start] +2ms (total: 2ms)<br>2026-12-04 14:55:28,503 INFO Node.js REPL config: disabled=false, default_version=node22, ports={node20:8192,node22:8092,node24:8392}<br>2026-12-04 14:55:28,503 INFO Python tool trace: false<br>2026-12-04 14:55:28,504 INFO Log stdout server: false<br>2026-12-04 14:55:28,508 TIMING [init_hook] +14ms (total: 16ms)<br>2026-12-04 14:55:28,509 INFO Creating user  |  |
| AIO Daemon 健康 | pass | 启动 3.39s HTTP 200 |  |
| OpenAPI / API 描述可获取 | pass | v1/openapi.json HTTP 200 paths=123 |  |
| 容器非 root | pass | uid=1000(gem) gid=1000(gem) groups=1000(gem) |  |
| CapDrop / no-new-privileges / Seccomp | pass | CapEff:	0000000000000000<br>NoNewPrivs:	1<br>Seccomp:	2<br>Seccomp_filters:	2 |  |
| RootFS 写入行为 | pass | 实际结果：WRITABLE（按安全档位记录，不降低隔离等级） |  |
| 共享内存 /dev/shm | pass | shm             2.0G     0  2.0G   0% /dev/shm |  |
| Shell 写入 /workspace | pass | HTTP 200 {'session_id': '708377ec-f227-44a8-9409-e33b2452f527', 'command_id': 'c325e578-0b21-4be9-a519-de94cbb74f05', 'command': "mkdir -p /workspace/poc && printf '%s' 'poc-5b248777115102ef' > /workspace/poc/unified.txt", 'status': 'completed', 'stdout': None, 'stderr': None, 'exit_code': 0, 'offset': 0, 'stderr_offset': 0, 'stdout_full_output_file_path': None, 'stderr_full_output_file_path': None} |  |
| AIO Files API 读取同一文件 | pass | HTTP 200 content='poc-5b248777115102ef' |  |
| Shell 读取同一文件 | pass | HTTP 200 {"session_id": "50ec7981-4da5-4066-84c8-d4679ed8a65f", "command_id": "4dababd9-ff18-4d4e-b2f2-5031507aca15", "command": "cat /workspace/poc/unified.txt", "status": "completed", "stdout": "poc-5b248777115102ef", "stderr": null, "exit_code": 0, "offset": 20, "stderr_offset": 0, "stdout_full_output_file_path": null, "stderr_full_output_file_path": null} |  |
| Computer 内项目服务 | pass | <html><title>POC</title><h1>poc-ok</h1></html> |  |
| Chromium 访问项目服务 | pass | navigate HTTP 200; text HTTP 200 "poc-ok" |  |
| 浏览器截图 | pass | HTTP 200 bytes=16491 |  |
| Chromium 访问公网 | pass | HTTP 200 {"success":true,"message":"Operation successful","data":{"url":"https://example.com/","title":"Example Domain","status":200,"load_time_ms":267.9008849954698},"hint":null} |  |
| CDP 可用 | pass | HTTP 200 cdp_url=ws://127.0.0.1:18080/cdp/devtools/browser/721bd006-a9c0-4691-8a3b-38dd571ff283 version=None |  |
| noVNC 页面 | pass | HTTP 200 bytes=15403 |  |
| 桌面进程 | pass | gem          297 /usr/bin/openbox --config-file /opt/gem/openbox.xml<br>gem          299 /usr/bin/Xvnc :99.0 -depth 24 -geometry 1280x1024 -localhost -rfbport 5900 -AlwaysShared -SecurityTypes None |  |
| 桌面与浏览器同一显示 | partial | 需人工通过 noVNC 观察；本脚本记录进程与 CDP 同时存在 |  |
| 浏览器下载写入 Workspace | pass | CDP=[{"id": 1, "result": {}}, {"id": 2, "result": {"targetId": "63B58A0E3429443D4BBC150905A7B804"}}] listing=/workspace/browser-downloads:<br>total 28<br>drwxr-xr-x 2 gem gem 4096 Dec  4 14:55 .<br>drwxr-xr-x 7 gem gem 4096 Dec  4 14:24 ..<br>-rw-r--r-- 1 gem gem   15 Dec  4 14:25 poc-download (1).txt<br>-rw-r--r-- 1 gem gem   15 Dec  4 14:26 poc-download (2).txt<br>-rw-r--r-- 1 gem gem   15 Dec  4 14:52 poc-download (3).txt<br>-rw-r--r-- 1 gem gem   15 Dec  4 14:55 poc-download (4).txt<br>-rw-r--r-- 1 gem gem   15 Dec  4 14:24 poc-download.txt<br><br>/workspace/Downloads:<br>total 8<br>drwxr-xr-x 2 gem gem 4096 Dec  4 14:24 .<br>drwxr-xr-x 7 gem gem 4096 Dec  4 14:24 ..<br> actual_download_dir=/workspace/browser-downloads |  |
| Workspace 文件摘要 | pass | 7b0a63e2aef557cd2fa94ee4b597012f2dad6c22f8dac8b08dbe7cfecf8feb8b |  |
| Browser 崩溃后自动恢复 | pass | before=True after=True recover=1.6s |  |
| Desktop 崩溃后自动恢复 | pass | before=True Xvnc_after=True noVNC=True recover=2.6s |  |
| Daemon 重启后恢复 | pass | 2.0s HTTP 200 |  |
| 重启后 Workspace 文件保留 | pass | poc-5b248777115102ef |  |
| 重启后运行时 Session 丢失范围 | pass | before=13 after=0 retained=0 retained_ids=[] | 旧 Shell Session 未保留（按允许重建处理） |
| 容器重建后 Workspace 保留 | pass | old_ip=172.17.0.3 ready=True 1.9s HTTP 200 poc-5b248777115102ef |  |

## 4. 性能与资源测量（真实 API 往返）

| 指标 | P50 (ms) | P95 (ms) | min | max | 样本 |
|---|---|---|---|---|---|
| shell | 360.0 | 375.0 | 344.0 | 391.0 | 10 |
| file | 351.5 | 360.0 | 328.0 | 360.0 | 10 |
| browser_info | 382.5 | 391.0 | 375.0 | 406.0 | 10 |

- 资源采样（空闲/浏览后）：`{"cpu_percent": "1.92%", "memory_usage": "746.1MiB / 4GiB", "memory_percent": "18.22%", "pids": "190"}`
- 组件重启：`{"browser_recover_seconds": 1.55, "browser_recovered": true, "desktop_recover_seconds": 2.64, "desktop_recovered": true}`
- 启动耗时：`3.39` s
- 重启恢复：`{"restart_seconds": 9.62, "ready_seconds": 1.95, "file_persisted": true, "sessions_before": 13, "sessions_after": 0, "sessions_retained": 0}`
- 容器重建：`{"recreate_seconds": 2.27, "ready_seconds": 1.92, "workspace_persisted": true}`

## 5. 未执行项与原因（不得用推断替代）

- 0/50/100ms RTT、2Mbps 限速、4/8 并发、2 小时长稳与帧龄/丢帧率：本 PoC 未执行；
  性能子集已由 `computer_perf.py` / `browser_screencast_perf.py` 单独执行，
  见 `09-performance-matrix.md`、`10-resolution-matrix.md`、`13*/13b*`。
- Browser UI（@agent-infra/browser-ui）Vue 组件兼容性：本次仅验证 CDP/REST，未集成前端组件。
- KasmVNC 对照：按任务书要求先验证 noVNC，未在本轮引入第二套桌面协议。
- 用户鼠标键盘接管与 Agent 输入暂停：需要真实交互客户端，本轮仅验证控制权 API 与桌面进程。

## 6. 结论

实际可启动档位：`hardened`（user=`1000:1000`, CapDrop=`True`, no-new-privileges=`True`, seccomp=unconfined=`False`）。

- 非 root + CapDrop=ALL + no-new-privileges + 默认 seccomp 下，Shell / Files / Browser / Desktop / noVNC / 重启与重建持久化均已真实通过；
- `hardened_readonly` 未通过：AIO 启动期需要写入 `/var/log/gem`、`/home/gem` 与 `/opt/gem` 下的运行配置，Computer 模板因此使用可写 RootFS，并以独立 Volume + tmpfs 限定可写范围（仍保持非 root / CapDrop / NNP / 默认 seccomp）；
- 若宿主禁用非特权 user namespace（本次 Docker Desktop 即如此，privileged 亦不可用），Chromium 必须以 `--no-sandbox` 运行；生产启用前必须在目标宿主验证 user namespace，否则需明确记录该浏览器沙箱降级；
- 该镜像仍为本地构建、未推送 Registry，启用前必须固定 RepoDigest 并在生产宿主复跑本脚本。

## 7. 定制镜像内容与复验说明

- 基础镜像：`ghcr.io/agent-infra/sandbox:1.11.0`，amd64 Manifest
  `sha256:9a597aaa3716aca2fd42a517ceedc41063e5ceedcef43eb68bf7c059c0128b7a`；
  基础镜像未声明 License Label，需向上游确认后再作为生产依赖；
- 构建：`sandbox/computer/build.sh`（上下文 `sandbox/`），构建期完成
  gem(1000) 创建、可写目录预置、AIO root-only 初始化适配、workspace-agent 注入；
  本次本地 PoC 使用的 Tag 为 `gap/computer-sandbox:1.0.0`（`build.sh` 默认
  Target 为 `general-agent-platform/computer-sandbox:1.0.0`，两者仅命名不同）；
- 本镜像 Image ID 为本地重建值，`RepoDigests` 为空；**不得**把本地 Tag 当作生产
  引用，必须 push 到受信 Registry 后固定 Manifest Digest；
- `hardened_readonly` 失败是 AIO 1.11.0 的启动期写入模型决定的，不是本次适配遗漏：
  `/opt/gem` 运行配置、`/var/log/gem`、`/home/gem` 均需可写；模板因此声明
  `read_only_rootfs=false`，可写范围由独立 Volume（`/workspace`、Browser Profile）
  与 tmpfs（`/tmp`、`/run`）约束；
- 组件重启证据：Browser 被杀后 1.6s 恢复（CDP 重新可用）、Desktop(Xvnc) 2.6s
  恢复且 noVNC 200、Daemon 重启 1.95s；
- `--no-sandbox` 只在 `BROWSER_NO_SANDBOX` 环境变量显式注入时出现（PoC 通过
  `--browser-no-sandbox` 开启）；生产由 `COMPUTER_BROWSER_NO_SANDBOX` 控制，
  默认 false。
