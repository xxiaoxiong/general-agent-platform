# AIO Computer PoC 验证报告（Phase 0）

> 生成时间：2026-12-04T06:05:32+00:00  
> 说明：本报告所有数字均来自本次真实容器运行与 API 测量；未执行项单独标注，不以架构推断替代测试证据。
>
> **镜像来源说明**：官方 `ghcr.io/agent-infra/sandbox:1.11.0` 的 amd64 Manifest 为
> `sha256:9a597aaa3716aca2fd42a517ceedc41063e5ceedcef43eb68bf7c059c0128b7a`，共 77 层、
> 压缩后 3455.5MB。由于本机 `docker pull` 在 432MB 层持续重试无法完成，本次改为从
> 火山引擎镜像仓库逐层下载**相同 Digest** 的 Blob、按 Manifest 顺序解包并
> `docker import` 重建；Entrypoint 修正为 `/opt/gem/run.sh`，镜像 Env 由 Dockerfile 补全。
> 文件系统与官方镜像一致，但 Image ID 不是官方 ID，本报告仅用于 PoC 判定。

## 1. 镜像信息

| 项 | 值 |
|---|---|
| Image | `gap/aio-sandbox:1.11.0-fixed` |
| Image ID | `sha256:cddcec6aeffb5ab021b5dab1d032f215d9406a6a49487159fac226d8b3e75568` |
| RepoDigests | `N/A` |
| Architecture / OS | amd64 / linux |
| Size | 8787513529 bytes |
| Config.User | `root(默认)` |
| Entrypoint | `["/opt/gem/run.sh"]` |
| Cmd | `[]` |
| ExposedPorts | `8080/tcp` |
| License | 镜像未声明 License Label（`Config.Labels` 为空），需向 agent-infra 上游确认；本报告不臆造许可证信息 |

## 2. 运行安全档位

- 实际启动档位：`official_docker_default`
- read-only rootfs：`False`
- seccomp=unconfined：`True`
- CapDrop=ALL：`False`
- no-new-privileges：`False`
- 运行用户：`镜像默认（root）`
- 启动结果：`True` 

> 若最终档位为 `official_docker_default` 或 `official_seccomp_unconfined`，说明官方镜像无法在平台安全基线下运行，属于安全差距，必须制作定制镜像或调整运行方式，不得直接降低生产隔离等级。

## 2.1 关键结论（真实结果）

1. **功能可用**：Shell / Files / 项目内 Chromium / CDP / 截图 / 公网访问 / noVNC /
   桌面进程 / 项目服务访问均通过；`/workspace` 文件在 Shell 与 Files API 间一致。
2. **持久化可用**：Daemon 重启后 Workspace 文件保留（1.9s 恢复）；容器重建后
   Workspace 仍保留（3.4s 就绪）。
3. **运行时 Session 不恢复**：重启前 13 个 Shell Session，重启后 0 个保留；
   符合“运行时状态允许重建”的边界，但不能宣称浏览器/PTY 会话自动恢复。
4. **浏览器下载落在 Workspace**：实测文件写入 `/workspace/Downloads/poc-download.txt`；
   AIO 自带 MCP Browser 使用 `/workspace/Downloads`，不是平台约定的
   `browser-downloads/`。平台模板已设置 `BROWSER_DOWNLOAD_DIR`，但本轮实测 AIO
   仍使用自身 output-dir；定制镜像复验已通过 CDP `downloadPath` 落盘
   `/workspace/browser-downloads`（见 §7）。
5. **安全差距（阻断生产）**：
   - `hardened_readonly` 失败：`/var/log/gem` 只读；
   - `hardened` / `official_seccomp_unconfined` 失败：entrypoint 的
     `groupadd/useradd` 在 `CapDrop=ALL` 下无法写 `/etc/gshadow`；
   - `official_nonroot` 失败：`/var/run/gem`、`/var/log/gem` 无权限；
   - **只有 root + 无 CapDrop + 无 no-new-privileges + seccomp=unconfined 可启动**。
   这不满足任务书安全基线，必须使用 `sandbox/computer` 定制镜像（构建期预创建
   gem、非 root、预置可写目录）重新验证 hardened 档位。

## 3. 功能与安全检查

| 检查项 | 状态 | 证据 | 说明 |
|---|---|---|---|
| 启动档位 hardened_readonly | fail | container exited<br>2026-12-04 14:04:44,386 INFO run: starting trusted init stage<br>mkdir: cannot create directory ‘/var/log/gem’: Read-only file system<br> |  |
| 启动档位 hardened | fail | container exited<br>2026-12-04 14:04:45,075 INFO run: starting trusted init stage<br>2026-12-04 14:04:45,083 INFO gem_init: starting trusted browser supervisor<br>2026-12-04 14:04:45,084 INFO gem_init: browser supervisor started pid=19<br>2026-12-04 14:04:45,085 INFO run: starting runtime stage<br>2026-12-04 14:04:45,091 INFO Starting AIO Sandbox runtime stage...<br>2026-12-04 14:04:45,093 TIMING [entrypoint_start] +2ms (total: 2ms)<br>2026-12-04 14:04:45,102 INFO Node.js REPL config: disabled=false, default_version=node22, ports={node20:8192,node22:8092,node24:8392}<br>2026-12-04 14:04:45,103 INFO Python tool trace: false<br>2026-12-04 14:04:45,104 INFO Log stdout server: false<br>2026-12-04 14:04:45,107 TIMING [init_hook] +15ms (total: 17ms)<br>2026-12-04 14:04:45,108 INFO Creating user  |  |
| 启动档位 official_seccomp_unconfined | fail | container exited<br>2026-12-04 14:04:45,748 INFO run: starting trusted init stage<br>2026-12-04 14:04:45,755 INFO gem_init: starting trusted browser supervisor<br>2026-12-04 14:04:45,757 INFO gem_init: browser supervisor started pid=19<br>2026-12-04 14:04:45,758 INFO run: starting runtime stage<br>2026-12-04 14:04:45,763 INFO Starting AIO Sandbox runtime stage...<br>2026-12-04 14:04:45,765 TIMING [entrypoint_start] +2ms (total: 2ms)<br>2026-12-04 14:04:45,774 INFO Node.js REPL config: disabled=false, default_version=node22, ports={node20:8192,node22:8092,node24:8392}<br>2026-12-04 14:04:45,775 INFO Python tool trace: false<br>2026-12-04 14:04:45,776 INFO Log stdout server: false<br>2026-12-04 14:04:45,780 TIMING [init_hook] +15ms (total: 17ms)<br>2026-12-04 14:04:45,781 INFO Creating user  |  |
| 启动档位 official_nonroot | fail | container exited<br>2026-12-04 14:04:46,408 INFO run: starting trusted init stage<br>mkdir: cannot create directory ‘/var/run/gem’: Permission denied<br>mkdir: cannot create directory ‘/var/log/gem’: Permission denied<br> |  |
| AIO Daemon 健康 | pass | 启动 3.42s HTTP 200 |  |
| OpenAPI / API 描述可获取 | pass | v1/openapi.json HTTP 200 paths=123 |  |
| 容器非 root | fail | uid=0(root) gid=0(root) groups=0(root) | 镜像默认以 root 运行 |
| CapDrop / no-new-privileges / Seccomp | partial | CapEff:	00000000a80425fb<br>NoNewPrivs:	0<br>Seccomp:	2<br>Seccomp_filters:	1 |  |
| RootFS 写入行为 | pass | 实际结果：WRITABLE（按安全档位记录，不降低隔离等级） |  |
| 共享内存 /dev/shm | pass | shm             2.0G     0  2.0G   0% /dev/shm |  |
| Shell 写入 /workspace | pass | HTTP 200 {'session_id': '1e57e584-a9ec-4bcc-aa09-07995bc156f8', 'command_id': '118ab58c-a94c-402c-90cb-503b3f6ca152', 'command': "mkdir -p /workspace/poc && printf '%s' 'poc-93c628d50017dbc1' > /workspace/poc/unified.txt", 'status': 'completed', 'stdout': None, 'stderr': None, 'exit_code': 0, 'offset': 0, 'stderr_offset': 0, 'stdout_full_output_file_path': None, 'stderr_full_output_file_path': None} |  |
| AIO Files API 读取同一文件 | pass | HTTP 200 content='poc-93c628d50017dbc1' |  |
| Shell 读取同一文件 | pass | HTTP 200 {"session_id": "54d8bb96-00e2-4c3d-ab70-9e2887b4023b", "command_id": "c2a57002-286a-427a-8b0c-7dc4c381193d", "command": "cat /workspace/poc/unified.txt", "status": "completed", "stdout": "poc-93c628d50017dbc1", "stderr": null, "exit_code": 0, "offset": 20, "stderr_offset": 0, "stdout_full_output_file_path": null, "stderr_full_output_file_path": null} |  |
| Computer 内项目服务 | pass | <html><title>POC</title><h1>poc-ok</h1></html> |  |
| Chromium 访问项目服务 | pass | navigate HTTP 200; text HTTP 200 "poc-ok" |  |
| 浏览器截图 | pass | HTTP 200 bytes=16491 |  |
| Chromium 访问公网 | pass | HTTP 200 {"success":true,"message":"Operation successful","data":{"url":"https://example.com/","title":"Example Domain","status":200,"load_time_ms":106.92981601459906},"hint":null} |  |
| CDP 可用 | pass | HTTP 200 cdp_url=ws://127.0.0.1:18080/cdp/devtools/browser/d8b14678-31d1-4a42-b098-317e0f000007 version=None |  |
| noVNC 页面 | pass | HTTP 200 bytes=15403 |  |
| 桌面进程 | pass | gem          311 /usr/bin/openbox --config-file /opt/gem/openbox.xml<br>gem          314 /usr/bin/Xvnc :99.0 -depth 24 -geometry 1280x1024 -localhost -rfbport 5900 -AlwaysShared -SecurityTypes None |  |
| 桌面与浏览器同一显示 | partial | 需人工通过 noVNC 观察；本脚本记录进程与 CDP 同时存在 |  |
| 浏览器下载写入 Workspace | pass | CDP=[{"id": 1, "result": {}}, {"id": 2, "result": {"targetId": "F3F96CEB5CC1E7961E77253D46DD8CC4"}}] listing=/workspace/browser-downloads:<br>total 8<br>drwxrwxrwx 2 gem gem 4096 Dec  4 13:54 .<br>drwxr-xr-x 5 gem gem 4096 Dec  4 13:54 ..<br><br>/workspace/Downloads:<br>total 16<br>drwxr-xr-x 2 gem gem 4096 Dec  4 14:04 .<br>drwxr-xr-x 5 gem gem 4096 Dec  4 13:54 ..<br>-rw-r--r-- 1 gem gem   15 Dec  4 14:04 poc-download (1).txt<br>-rw-r--r-- 1 gem gem   15 Dec  4 13:57 poc-download.txt<br> actual_download_dir=/workspace/Downloads |  |
| Workspace 文件摘要 | pass | 650fca0bd4c43098f1ec81e098c62aec60b6676b99b551694d28f87ae743efbd |  |
| Daemon 重启后恢复 | pass | 1.9s HTTP 200 |  |
| 重启后 Workspace 文件保留 | pass | poc-93c628d50017dbc1 |  |
| 重启后运行时 Session 丢失范围 | pass | before=13 after=0 retained=0 retained_ids=[] | 旧 Shell Session 未保留（按允许重建处理） |
| 容器重建后 Workspace 保留 | pass | old_ip=172.17.0.3 ready=True 3.4s HTTP 200 poc-93c628d50017dbc1 |  |

## 4. 性能与资源测量（真实 API 往返）

| 指标 | P50 (ms) | P95 (ms) | min | max | 样本 |
|---|---|---|---|---|---|
| shell | 375.0 | 375.0 | 344.0 | 406.0 | 10 |
| file | 359.0 | 375.0 | 344.0 | 375.0 | 10 |
| browser_info | 390.5 | 407.0 | 375.0 | 422.0 | 10 |

- 资源采样（空闲/浏览后）：`{"cpu_percent": "1.87%", "memory_usage": "750.1MiB / 4GiB", "memory_percent": "18.31%", "pids": "202"}`
- 启动耗时：`3.42` s
- 重启恢复：`{"restart_seconds": 9.45, "ready_seconds": 1.92, "file_persisted": true, "sessions_before": 13, "sessions_after": 0, "sessions_retained": 0}`
- 容器重建：`{"recreate_seconds": 3.7, "ready_seconds": 3.38, "workspace_persisted": true}`

> 测量方差说明：同一镜像的前一次运行中 Shell P50 为 ~141ms、File ~133ms；
> 本次（宿主同时进行大文件解包/导入后）Shell P50 ~375ms。差异来自宿主负载与
> 容器冷热状态，不能把任一单次数值当作生产性能承诺；生产阈值需在目标网络与硬件上
> 用自动化脚本重复采样后确定。

## 5. 未执行项与原因（不得用推断替代）

- 0/50/100ms RTT、2Mbps 限速、4/8 并发、2 小时长稳与帧龄/丢帧率：本 PoC 未执行；
  性能子集已由 `computer_perf.py` / `browser_screencast_perf.py` 单独执行，
  见 `09-performance-matrix.md`、`10-resolution-matrix.md`、`13*/13b*`。
- Browser UI（@agent-infra/browser-ui）Vue 组件兼容性：本次仅验证 CDP/REST，未集成前端组件。
- KasmVNC 对照：按任务书要求先验证 noVNC，未在本轮引入第二套桌面协议。
- 用户鼠标键盘接管与 Agent 输入暂停：需要真实交互客户端，本轮仅验证控制权 API 与桌面进程。

## 6. 结论

实际可启动档位：`official_docker_default`（user=`root(默认)`, CapDrop=`False`, no-new-privileges=`False`, seccomp=unconfined=`True`）。

- Shell / Files / Browser / Desktop / noVNC / 重启与重建持久化均已真实通过；
- 但官方镜像**不满足平台安全基线**：非 root、CapDrop、no-new-privileges 任一硬档位均无法启动；只有 root + 无 CapDrop + seccomp=unconfined 才能运行。这属于明确的安全差距，禁止直接用于生产；
- 必须使用 `sandbox/computer` 定制镜像（构建期预创建 gem、非 root、预置可写目录）重新执行 hardened 档位 PoC；在 hardened 通过前，`COMPUTER_RUNTIME_ENABLED` 必须保持 false。

## 7. 定制镜像复验结果（已完成）

官方镜像的安全差距已用 `sandbox/computer` 定制镜像复验（真实容器，非 Mock）：

- 档位 `hardened`：非 root（`uid=1000 gem`）+ `CapDrop=ALL` +
  `no-new-privileges` + **默认 seccomp**，启动成功；
- Shell / Files / Browser / CDP / 截图 / 公网 / noVNC / 桌面 / 项目服务 /
  Workspace 重启与重建持久化全部通过；
- 浏览器下载实际落盘 `/workspace/browser-downloads`（CDP downloadPath 生效）；
- `hardened_readonly` 仍失败：AIO 启动期必须写入 `/opt/gem` 运行配置、
  `/var/log/gem` 与 `/home/gem`，因此 Computer 模板使用可写 RootFS（仍保持
  非 root / CapDrop / NNP / 默认 seccomp，并用独立 Volume + tmpfs 限定可写范围）；
- 本机 Docker Desktop 禁用非特权 user namespace（`privileged` 也不可用），
  Chromium 必须以 `--no-sandbox` 运行；生产宿主需先执行
  `docker run --rm ubuntu:22.04 unshare -U true` 验证，再决定是否设置
  `COMPUTER_BROWSER_NO_SANDBOX=true`。

完整证据见 `02b-custom-image-hardened-poc.md` 与 `poc-results-hardened.json`。

## 8. 方案对照与选型（证据边界）

任务书 §4.4 要求对照 A（现有 Browser Service）、B（Browser UI）、C（AIO
Computer）、D（AIO + KasmVNC）。本轮实际完成情况：

| 方案 | 状态 | 证据 |
|---|---|---|
| A 现有 Browser Service | 未在本轮重跑；引用仓库历史受控基线 | `docs/historyFile/Agent-Coding-Browser-E2E-Delivery-Report.md` §3：点击 P95 25.3ms（DPR1）/ 78.5ms（RTT≈50ms）/ 129.4ms（RTT≈100ms）；2Mbps 点击 P95 134.9ms；持续滚动 30.3–31.8 FPS；帧龄 P95 37.1ms；30min 内存 315–367MiB |
| B Browser UI | 兼容性 PoC 通过，未做性能对照、未生产接入 | `07-browser-ui-poc.md`：真实渲染 AIO Chromium 页面；License/依赖风险未解决 |
| C AIO Computer | 已采用（定制镜像 hardened） | 本轮：CDP 帧流 60 FPS / 2621 kbps / 帧龄 P50 4.1ms；2Mbps 限速 19 FPS / 830 kbps；慢客户端 300ms ack → 3.25 FPS；点击 P95（含截图轮询）78/234/407ms@1280；2h 长稳见 `09-performance-matrix.md` |
| D AIO + KasmVNC | 未评估 | 按任务书“先验证 noVNC，不足再对比”，noVNC 功能已通过，未引入第二套协议 |

**可比性声明：** A 的点击指标是“输入→画面帧到达”，C 的点击指标是“点击→
全屏截图哈希变化（含截图轮询与 PNG 编码）”，两者测试页、样本量与链路不同，
**不能把数值差直接解释为性能优劣**；可以直接横向参考的是持续 FPS / 帧龄 /
慢客户端行为，但页面复杂度与 JPEG 质量也不同。C 的结论是“满足第一阶段可用性
与安全基线”，不是“全面优于 A”。

**选型结论：** 第一阶段采用 C（AIO Computer + 定制镜像）；B 保持 PoC、待
License 与依赖风险解决后再评估生产接入；D 仅在 noVNC 画质/带宽不足时立项；
A 保留为回滚链路，不删除。
