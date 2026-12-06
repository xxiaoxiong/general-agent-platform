# AIO Computer PoC 验证报告（Phase 0）

> 生成时间：2026-12-04T08:37:32+00:00  
> 说明：本报告所有数字均来自本次真实容器运行与 API 测量；未执行项单独标注，不以架构推断替代测试证据。
>
> **构建说明：** 本轮 `1.0.1` 是在本地 `1.0.0` 基础上仅替换 `healthcheck.sh`
> （LF 归一化）的复验镜像，用于证明 HEALTHCHECK 缺陷已修复；正式构建应使用
> 仓库内 `sandbox/computer/Dockerfile`（已包含同样的 LF 归一化）+ 官方
> AIO 1.11.0 基础镜像，并固定 Registry Digest。

## 1. 镜像信息

| 项 | 值 |
|---|---|
| Image | `gap/computer-sandbox:1.0.1` |
| Image ID | `sha256:2a52fd028e7b295c362372cf36b4d731c01b140ee535a14ea0eacc3d7a4bdfc9` |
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

> 若最终档位为 `official_docker_default` 或 `official_seccomp_unconfined`，说明官方镜像无法在平台安全基线下运行，属于安全差距，必须制作定制镜像或调整运行方式，不得直接降低生产隔离等级。

## 3. 功能与安全检查

| 检查项 | 状态 | 证据 | 说明 |
|---|---|---|---|
| 启动档位 hardened_readonly | fail | container exited<br>2026-12-04 16:36:37,702 INFO run: starting trusted init stage<br>2026-12-04 16:36:37,709 INFO gem_init: starting trusted browser supervisor<br>2026-12-04 16:36:37,711 INFO gem_init: browser supervisor started pid=20<br>2026-12-04 16:36:37,712 INFO run: starting runtime stage<br>2026-12-04 16:36:37,718 INFO Starting AIO Sandbox runtime stage...<br>2026-12-04 16:36:37,720 TIMING [entrypoint_start] +2ms (total: 2ms)<br>2026-12-04 16:36:37,729 INFO Node.js REPL config: disabled=false, default_version=node22, ports={node20:8192,node22:8092,node24:8392}<br>2026-12-04 16:36:37,730 INFO Python tool trace: false<br>2026-12-04 16:36:37,731 INFO Log stdout server: false<br>2026-12-04 16:36:37,734 TIMING [init_hook] +14ms (total: 16ms)<br>2026-12-04 16:36:37,735 INFO Creating user  |  |
| AIO Daemon 健康 | pass | 启动 2.17s HTTP 200 |  |
| 容器 HEALTHCHECK | pass | status=healthy 4.1s |  |
| OpenAPI / API 描述可获取 | pass | v1/openapi.json HTTP 200 paths=123 |  |
| 容器非 root | pass | uid=1000(gem) gid=1000(gem) groups=1000(gem) |  |
| CapDrop / no-new-privileges / Seccomp | pass | CapEff:	0000000000000000<br>NoNewPrivs:	1<br>Seccomp:	2<br>Seccomp_filters:	2 |  |
| RootFS 写入行为 | pass | 实际结果：WRITABLE（按安全档位记录，不降低隔离等级） |  |
| 共享内存 /dev/shm | pass | shm             2.0G     0  2.0G   0% /dev/shm |  |
| Shell 写入 /workspace | pass | HTTP 200 {'session_id': 'e6941e7c-f72c-4c4d-a4c0-8bc8620fa690', 'command_id': '7b4fcd03-7186-4c46-b638-ebad83a2e171', 'command': "mkdir -p /workspace/poc && printf '%s' 'poc-b6b3fe44592dfaf2' > /workspace/poc/unified.txt", 'status': 'completed', 'stdout': None, 'stderr': None, 'exit_code': 0, 'offset': 0, 'stderr_offset': 0, 'stdout_full_output_file_path': None, 'stderr_full_output_file_path': None} |  |
| AIO Files API 读取同一文件 | pass | HTTP 200 content='poc-b6b3fe44592dfaf2' |  |
| Shell 读取同一文件 | pass | HTTP 200 {"session_id": "760b8dd2-1b3b-4fa2-9d4b-a9e42026d76b", "command_id": "be8f430d-7d0c-4ebb-985a-871f6416a04b", "command": "cat /workspace/poc/unified.txt", "status": "completed", "stdout": "poc-b6b3fe44592dfaf2", "stderr": null, "exit_code": 0, "offset": 20, "stderr_offset": 0, "stdout_full_output_file_path": null, "stderr_full_output_file_path": null} |  |
| Computer 内项目服务 | pass | <html><title>POC</title><h1>poc-ok</h1></html> |  |
| Chromium 访问项目服务 | pass | navigate HTTP 200; text HTTP 200 "poc-ok" |  |
| 浏览器截图 | pass | HTTP 200 bytes=16491 |  |
| Chromium 访问公网 | pass | HTTP 200 {"success":true,"message":"Operation successful","data":{"url":"https://example.com/","title":"Example Domain","status":200,"load_time_ms":838.8650700217113},"hint":null} |  |
| CDP 可用 | pass | HTTP 200 cdp_url=ws://127.0.0.1:18080/cdp/devtools/browser/deee6cda-3c68-4536-a47a-58057a4d5c8d version=None |  |
| noVNC 页面 | pass | HTTP 200 bytes=15403 |  |
| 桌面进程 | pass | gem          300 /usr/bin/openbox --config-file /opt/gem/openbox.xml<br>gem          302 /usr/bin/Xvnc :99.0 -depth 24 -geometry 1280x1024 -localhost -rfbport 5900 -AlwaysShared -SecurityTypes None |  |
| 桌面与浏览器同一显示 | partial | 需人工通过 noVNC 观察；本脚本记录进程与 CDP 同时存在 |  |
| 浏览器下载写入 Workspace | pass | CDP=[{"id": 1, "result": {}}, {"id": 2, "result": {"targetId": "0A22A8F2F8263BA4C36829C449D6EF1E"}}] listing=/workspace/browser-downloads:<br>total 12<br>drwxr-xr-x 2 gem gem 4096 Dec  4 16:36 .<br>drwxr-xr-x 6 gem gem 4096 Dec  4 16:36 ..<br>-rw-r--r-- 1 gem gem   15 Dec  4 16:36 poc-download.txt<br> actual_download_dir=/workspace/browser-downloads |  |
| Workspace 文件摘要 | pass | 3dc621a5d2ba29e2e67ccf279bfda8a79d80733f0e36dfccbd607495205ceec6 |  |
| Browser 崩溃后自动恢复 | pass | before=True after=True recover=1.6s |  |
| Desktop 崩溃后自动恢复 | pass | before=True Xvnc_after=True noVNC=True recover=2.8s |  |
| Daemon 重启后恢复 | pass | 2.1s HTTP 200 |  |
| 重启后 Workspace 文件保留 | pass | poc-b6b3fe44592dfaf2 |  |
| 重启后运行时 Session 丢失范围 | pass | before=13 after=0 retained=0 retained_ids=[] | 旧 Shell Session 未保留（按允许重建处理） |
| 容器重建后 Workspace 保留 | pass | old_ip=172.17.0.4 ready=True 1.9s HTTP 200 poc-b6b3fe44592dfaf2 |  |

## 4. 性能与资源测量（真实 API 往返）

| 指标 | P50 (ms) | P95 (ms) | min | max | 样本 |
|---|---|---|---|---|---|
| shell | 367.5 | 406.0 | 343.0 | 469.0 | 10 |
| file | 360.0 | 484.0 | 343.0 | 485.0 | 10 |
| browser_info | 398.5 | 422.0 | 359.0 | 531.0 | 10 |

- 资源采样（空闲/浏览后）：`{"cpu_percent": "1.69%", "memory_usage": "744.6MiB / 4GiB", "memory_percent": "18.18%", "pids": "189"}`
- 组件重启：`{"browser_recover_seconds": 1.55, "browser_recovered": true, "desktop_recover_seconds": 2.81, "desktop_recovered": true}`
- 启动耗时：`2.17` s
- 容器 HEALTHCHECK：`{"status": "healthy", "ok": true, "seconds": 4.14}`
- 重启恢复：`{"restart_seconds": 9.72, "ready_seconds": 2.08, "file_persisted": true, "sessions_before": 13, "sessions_after": 0, "sessions_retained": 0}`
- 容器重建：`{"recreate_seconds": 2.28, "ready_seconds": 1.91, "workspace_persisted": true}`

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
