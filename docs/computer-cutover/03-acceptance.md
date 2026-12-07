# 03 验收记录（真实 Docker / 真实 Chromium / 真实模型）

> 环境：Docker Desktop（WSL2），Compose `general-agent-platform`。
> **最终发布镜像：** `127.0.0.1:5000/general-agent-platform/computer-sandbox@sha256:cd8d37bdd8afc56e471e5c6397469f8bbedced2d53bae91dd88342154611fbee`
> （2.4.0：最新帧中继 + 前端质量上报 + 五档码率/分辨率自适应）；backend/runner/frontend 2.4.0；
> 资源档 `computer`（2 CPU / 4 GiB / 2048 PIDs / 10 GiB）。
> 镜像仓库名已统一为 `general-agent-platform/computer-sandbox`，Digest 不变；
> 历史证据保留采集时的 `gap/` 仓库名。
> **最终运行环境：** 项目 72（Workspace 70，Sandbox **164 Generation 8**，`computer-browser v2`）。
> 历史证据章节保留当时版本：`gap/computer-sandbox:2.0.0`（106 g2 / 125 g3 / 132 g4 / 134 g5）、
> `2.1.0`（134 g5）、`2.2.0`（136 g6）、`2.3.0`（163 g7）；旧 Sandbox：64 g1 / 124 g2；
> 模型：`agnes-3.0-flash`。本地 Registry 已固定 2.0.0 / 2.1.0 / 2.2.0 / 2.3.0 / 2.4.0 五个 Digest。

## 0. 验收脚本入口

```text
# 一键端到端验收（preflight → 静态门禁 → 网络对抗 → 动态帧率/首帧 P95 → 点击 → 滚动 → 终端 → 文件面板 → 接管）
python backend/tests/e2e/run_acceptance.py \
    --conversation 506 --workspace 70 --project 72 --service-port 18081 \
    --output docs/computer-cutover/evidence/acceptance-report.json

# 可选重型步骤（会创建/删除临时 Computer、使用链路代理或重启 Runner）
python backend/tests/e2e/run_acceptance.py ... --with-concurrency
python backend/tests/e2e/run_acceptance.py ... --with-weak-net
python backend/tests/e2e/run_acceptance.py ... --with-runner-failure

# 长稳（多工具/画面 + 空闲唤醒 + Computer 内后台心跳）
# 2 h 证据在 2.3.0/g7 上采集；最终 8 h 在 2.4.0/g8 上采集
python backend/tests/e2e/computer_stability_probe.py --minutes 120 \
    --conversation 506 --workspace 70 --container gap-sbx-163-g7 \
    --output docs/computer-cutover/evidence/e12-stability-2h.json
python backend/tests/e2e/computer_stability_probe.py --minutes 480 \
    --conversation 506 --workspace 70 --container gap-sbx-164-g8 \
    --idle-every-minutes 30 --idle-seconds 180 --heartbeat \
    --output docs/computer-cutover/evidence/e12-soak-8h.json
# 本次实际在 6 h 19 min 按用户要求停止采样，未生成 8h 文件；
# 实际证据为 evidence/e12-soak-partial-6h.json（不计为 8h PASS）。
```

脚本只汇总真实探针退出码与机器可读证据；任一必需步骤失败即 `status=FAIL` 并非零退出。

历史 Run 的机器可读轨迹由 `backend/tests/e2e/export_run_trace.py` 从生产库只读导出
（Run / 工具执行账本 / Run 事件 / Computer 绑定 / 浏览器会话 / 下载），
文件为 `evidence/run-trace-e01|e02|e04|e05|e06|e11.json`。

前置 fixture 站点部署在项目 72 的 `/workspace/e2e-fixture`（由
`e2e-fixture` 服务在 18081 端口提供）。仓库源文件：
`backend/tests/e2e/fixtures/site/`（`index / dynamic / clickcount / clickgrid /
scroll.html / data.csv / upload.txt`），部署命令：

```bash
docker cp backend/tests/e2e/fixtures/site/. gap-sbx-<id>-g<gen>:/workspace/e2e-fixture/
```

`scroll.html` 为高 16000px 的滚动页（40 行 × 400px，高于探针 20 步 × 600px
的滚动总量，避免中途触底），用于任务书“动态内容 + 滚动”SLO。

## 1. 环境与切换证据

```text
docker compose --env-file docker/.env -f docker/docker-compose.yml config --services
→ 无 browser-service
docker ps --filter name=ai_plat_browser_service
→ 不存在（本轮已停止旧全局浏览器）
```

- 浏览器会话 `brbd7bae9ec90a4242ae5fb3262ff5e0`：
  - `project_id=72, workspace_id=70, sandbox_id=64, sandbox_generation=1`
  - `mode=local`，`current_url=http://127.0.0.1:18081/`，`current_title=E2E Fixture`
- 最终部署复核会话 `br651fb6656fcb46bdbcf9fdd1e3447d`：
  - `sandbox_id=64, sandbox_generation=1, mode=agent`，
    `current_url=https://example.com/`，`current_title=Example Domain`
  - 证明最终 backend 镜像 → Runner Gateway → 容器内 Chromium 仍然可用。
- 同一 Sandbox 内：
  - `GET :9300/health` → 200（容器内 browser_service）
  - `GET :9222/json/version` → Chrome/146.0.7680.31
  - `/sys/fs/cgroup/pids.max=2048`，`memory.max=4294967296`
- 模板换代（Generation 2）：
  - `computer-browser v2` 声明并实测 `shell/files/browser/browser_ui/cdp/desktop/vnc/computer_use`
    全部 `available`，`runtime_health_status=healthy`；
  - `workspace-basic` 已停用（`enabled=false`），新 Sandbox 无法再选择；
  - 生产配置仍拒绝 `SANDBOX_RUNTIME_TEMPLATE=workspace-basic`。

## 2. 确定性工具级 E2E（不依赖模型）

脚本：`C:\Users\Administrator\AppData\Local\Temp\e2e_computer_tools.py`
（在 backend 容器内以 `PYTHONPATH=/app` 调用真实 `session_service` 与 `ComputerRuntimeFacade`）。

| 步骤 | 结果 |
| --- | --- |
| `browser_open` 项目预览地址 | 解析为 `http://127.0.0.1:18081/`（同容器 local 模式） |
| `browser_snapshot` | 标题 `E2E Fixture`，元素 e1 下载链接 / e2 file input |
| `browser_click(e1)` | `succeeded`，触发 `data.csv` 下载 |
| `browser_download` | size=12，sha256=`b9485148546419a0f6a85e8d708c923557c15d7f3c7d078ef1fa7f7c0f57d5a5`，path=`browser-downloads/{session}/d1-data.csv` |
| `ComputerRuntimeFacade.run_command` | `sha256sum` 返回**同一哈希**，`stat` 返回 12 字节；退出码 0 |
| `browser_upload` | 直接选择 `/workspace/e2e-fixture/upload.txt`（20 字节），页面文本变为 `uploaded:upload.txt:20` |
| 文件搬运 | 下载只登记 Workspace 路径；上传只传 `workspace_path`，无 Backend Base64 内部往返 |

结论：浏览器、Shell、文件、项目服务位于同一 Sandbox；E04 核心链路 **PASS**。
机器可读轨迹：`evidence/run-trace-e04.json`（会话 `brff3f3f...` 绑定 Sandbox 64 g1，
下载 `data.csv` 12 B / sha256 `b9485148...d5a5` / `browser-downloads/.../d1-data.csv`）。

## 3. 真实模型 Agent Run

### Run A：`81be1b45da7948009f1b963f2dd8fab2`（首次完整任务）

- 15 次工具调用，包含：
  `browser_open → browser_snapshot → browser_click → browser_download → read_file → execute_command(sha256sum)`
- 实际下载到 `browser-downloads/brf7d9.../d1-data.csv`，Shell 哈希
  `b9485148...d5a5` 与下载记录一致；模型又把文件复制到 `/workspace/data.csv`。
- 最终状态 `failed`，唯一阻断项：
  `delivery_path: 声称已保存文件，但工作区没有对应写入记录：data.csv`。
- 这是验收账本的误判：文件真实存在且 Shell 哈希一致，但最后一次修复轮次发生在
  第二次验收之后，验收未重跑（`stop_reason=rounds`）。该问题属于既有的
  completion review 循环，不是浏览器/Computer 数据面失败。

### Run B：`94a9442fb7e54bc697815ffe491eb7aa`（验证型，goal_mode）

- 状态 **completed**，9 次工具调用，10 次模型调用，251.58s，Goal 100%。
- 浏览器会话 `brbd7b...`：sandbox 64 / generation 1 / mode local / 标题 `E2E Fixture`。
- `browser_download` 记录 size=12、sha256=`b9485148...d5a5`；
  `execute_command` 对同一文件执行 `sha256sum` 并得到一致结果。
- 结论：真实模型 → Browser Tools → Runner Gateway → 容器内 Chromium / Shell 闭环 **PASS**。

## 3.1 补充验收（真实 MySQL / Runner / Computer）

### P1 并发 Provision（20 并发）

脚本：`/tmp/e2e_concurrent_provision.py`（真实 MySQL，fake runner 只计数，不启动容器）。

```json
{"results": [105,105,105,105,105,105,105,105,105,105,105,105,105,105,105,105,105,105,105,105],
 "errors": [], "sandbox_rows": [[105, 1]], "job_count": 1,
 "reservation_count": 1, "unique_sandbox_ids": 1}
```

结论：20 个并发请求只产生 **1 个 Sandbox / 1 个 Job / 1 个 Reservation**。
实现关键：等待用户锁后使用**加锁读**重新检查最新已提交代际（REPEATABLE READ 下
普通 SELECT 看不到并发事务刚提交的行）。

### P3 命令经 Facade（真实 Sandbox 106 / Generation 2）

脚本 `/tmp/e2e_facade_command.py` 调用 `sandbox_tools.handle_execute_command`，
在 `COMPUTER_RUNTIME_ENABLED=true` 下进入 `ComputerRuntimeFacade.run_command`：

```text
STATUS succeeded
P3_FACADE_OK
b9485148546419a0f6a85e8d708c923557c15d7f3c7d078ef1fa7f7c0f57d5a5  /workspace/e2e-fixture/data.csv
退出码: 0
```

同一个 `execute_command` 结果证明命令、文件与浏览器下载物位于同一 Workspace。
stderr 仅有容器内 `ln: /home/sandbox/.fnm_shell` 初始化告警，不影响命令结果。

### E05 纯视觉 GUI 与 DOM 交替（Generation 2）

1. 通过项目预览 Grant 打开服务 42：`tool_open` 解析为
   `http://127.0.0.1:18081/`（local 模式），DOM 快照标题 `E2E Fixture`。
2. `facade.desktop_screenshot` 返回 26,848 字节 PNG；
   `facade.desktop_action` 依次执行 `ctrl+l`、输入
   `http://127.0.0.1:18081/?e05=desktop`、`Return`。
3. 再次 DOM 快照：URL 变为 `http://127.0.0.1:18081/?e05=desktop`，
   证明桌面键盘动作与 DOM 观察来自同一 Chromium。
4. 桌面坐标点击 `(60, 205)` 命中页面 `download data.csv` 链接：
   - 浏览器会话 `br78620fa74faf4b0995b55449948a67` 新增下载
     `browser-downloads/.../d1-data.csv`，12 字节，
     sha256=`b9485148...d5a5`；
   - Shell 对同一路径执行 `sha256sum` 得到相同哈希。
5. 截图 `e05_desktop_before.png`（26,848 B）与
   `e05_desktop_after.png`（46,618 B）保存在验收临时目录。

结论：视觉桌面截图、键盘/坐标动作与 DOM 快照交替操作同一 Chromium，**PASS**。
机器可读证据：`evidence/run-trace-e05.json`（会话 `br78620f...` 绑定 Sandbox 106 g2，
桌面坐标点击产生的 `data.csv` 12 B / sha256 `b9485148...d5a5`）、
`evidence/e05-desktop-before.png`（26,848 B）、`evidence/e05-desktop-after.png`（46,618 B）。
最终 2.4.0/g8 复测由 `backend/tests/e2e/desktop_dom_probe.py` 执行并输出
`evidence/e05-desktop-dom-g8.json`（桌面截图哈希、DOM URL 变化、桌面坐标下载与
`sha256sum`/`stat` 一致断言）。
发现并修复：AIO `/v1/bash/exec` stdout 50KB 截断导致桌面截图 base64 解码失败；
改为截图落盘后经文件 API 读取完整内容，并新增回归用例
`test_desktop_screenshot_reads_full_base64`。

### E06 Generation 更新与旧资源失效（Generation 1 → 2）

```text
BEFORE 64 g1 ready template computer-browser v1
OLD_TICKET ct2035...7217  → 置换后 verify: REJECTED「Computer 访问票据已撤销」
OLD_SESSIONS: brb21b... / bref05... → interrupted（其余已 closed）
旧容器删除 → stopped
NEW_QUEUED 106 g2 template v2
NEW_STATE 106 g2 ready
文件: /workspace/e2e-fixture/data.csv sha256=b948...d5a5（与换代前一致）
```

结论：新 Generation 使用同一 Workspace Volume，项目文件保留；旧访问票据被撤销，
旧活动 BrowserSession 标记 `interrupted`，不存在旧容器继续服务。
（Worker 重启 / 浏览器崩溃 / 非幂等动作重放已由后续 E06 故障注入与最终 2.2.0 验收补齐。）

### E01 无项目对话 CSV 下载 + Python 分析 + 产物下载（PASS）

- 会话 504 创建时**未显式选择项目**，平台自动挂接默认项目 19；
  Computer 为 Sandbox 125 Generation 3（模板 `computer-browser v2`）。
- Run `4d53b4213c404e56a2db98b9dcccf597`：`status=completed`，
  最终验收 `answer_present / artifact_produced / action_evidence` 全部 passed。
- 浏览器链路：
  - `get_preview_url(csv-fixture)` → 预览地址；
  - `browser_open` 解析为同容器 `http://127.0.0.1:18101/`（local 模式）；
  - `browser_click(download data.csv)` → `browser_download`：
    60 字节，sha256=`6e106e8a75fe72699228f7415e255ef28df8fff275c35fc1edb063ac0b35db53`，
    path=`browser-downloads/br15de7.../d1-data.csv`。
- Shell 对同一路径 `sha256sum` 得到相同哈希。
- Python 分析结果：5 行、amount 总和 580.0、按 region 汇总
  north=150 / south=80 / east=200 / west=150。
- 产物：
  - `/workspace/analysis/summary.json` 255 字节，
    sha256=`01ea17c77693ed2283f0b21af67c7e12ca1c22f83398b3ff53030d08671f1494`；
  - `/workspace/analysis/report.md` 487 字节，
    sha256=`9001ddd629f52961ada3f3137f9cf07fdb55a868b99999d0367ac6f30d287560`。
- 通过平台 artifact API 下载两份产物，宿主侧 SHA-256 与上述值完全一致。
- 机器可读轨迹：`evidence/run-trace-e01.json`（Run `4d53b421...`：7 次工具执行、
  273 个 Run 事件、Computer 绑定 Workspace 19 / Sandbox 125 g3 / 模板 v2 /
  能力快照 healthy、下载 60 B / sha256 `6e106e8a...`）。
- 修复的阻断项：`browser_open/browser_navigate/browser_download` 等浏览器工具
  未被归入“受控浏览器交互”，导致步骤验收把成功的浏览器步骤误判为
  `external_operation` 并停止；已补齐分类并加回归断言。

### E02 项目 Web 应用开发 / 浏览器验收 / 自动修复（PASS）

- 项目 72 / Workspace 70 / Sandbox 106 Generation 2 / 容器 `gap-sbx-106-g2`。
- 预置 `/workspace/e2e-webapp/app.py` 含两个可验证缺陷：
  1. 空标题被写入 `TODOS`，无 `Title is required`；
  2. `Total` 恒为 `len(TODOS)+1`，与 `li.todo` 数量不一致。
- Run `4ecc448c70ef48d8b6ec342045b02d77`（会话 506）：
  - `start_service(e2e-webapp, 18100)` → healthy；
  - 修复前浏览器快照：`Total: 3` / 1 个 `li.todo`；
    空标题后 `Total: 4` 且无错误；
  - `edit_file` 修复后 `app.py` sha256
    `1a139ce5...d522bc0` → `5d81f565...f8c2`；
  - `restart_service` 后重新 `browser_open`：
    初始 `Total: 0`；提交 Buy milk 后 `Total: 1` + 唯一 `li.todo=Buy milk`；
    提交空标题后 `Total: 1` + `Title is required`，列表不增加；
  - 最终验收 `answer_present / artifact_produced / action_evidence` 全部 passed。
- 产物通过 artifact API 下载：
  - `EVIDENCE.md` 3,516 B，sha256 `26ea3e74...1c46`；
  - `app.py` 2,236 B，sha256 `5d81f565...f8c2`。
- 修复的阻断项：`browser_verified` 只接受 `mode=preview`，Computer 的
  project-local 会话是 `mode=local`，导致真实浏览器验收被判缺失；已同时接受
  `preview/local`（标题/URL/操作/状态变化仍按原规则校验）。
- 机器可读轨迹：`evidence/run-trace-e02.json`（Run `4ecc448c...`：29 次工具执行、
  365 个 Run 事件、Computer 绑定 Workspace 70 / Sandbox 106 g2 / 模板 v2；
  浏览器会话 `br27edff...` 绑定 106 g2）。

### E07 多项目 / 多用户 / Team 隔离（PASS）

- 新项目 `E07-Team-A`（Project 97 / Workspace 95 / Sandbox 127 g1，
  容器 `gap-sbx-127-g1`、网络 `gap-net-127-g1`、Volume
  `gap-ws-6f5aaf...7019`）与项目 72 的 Sandbox 106 / Volume
  `gap-ws-2e6e58...a9`、网络 `gap-net-106-g2` 完全独立。
- ACL：
  - 非成员访问 → `SandboxNotFoundError（项目不存在）`；
  - 成员 `viewer`：可查看，`operator` 权限不足；
  - 成员升级 `operator`：可执行操作。
- 配额：owner 已有 1 个活动 Sandbox，再加入 2 个模拟活动 Sandbox 后，
  第 3 个进入 `check_quota` → `SandboxQuotaError（已达到用户最大活动 Sandbox 数 2）`。
- 同一 Computer、同一项目、两名成员：
  - 成员 A 的 BrowserContext 写入 `document.cookie=e07=secretA`；
  - 成员 B 的 BrowserContext 读取为 `cookie:none`；
  - 证明浏览器 Cookie/登录态按 BrowserContext/会话隔离，不共享队友私有登录态。
- Profile 持久化策略：当前只启用临时 Context，不持久化 Cookie/密码；
  因此不存在“项目共享默认 Profile”导致的登录态泄露。若后续启用持久 Profile，
  需按用户加密隔离并补充审计。

### E08 新部署与存量 Workspace 升级（PASS）

- 默认 Compose 无 `browser-service`（`docker compose config --services` 验证）。
- 存量升级实测（Workspace 19，legacy Sandbox 19 Generation 1 → 125 Generation 3）：
  - 旧：`pid_limit=256`、`memory=1 GiB`、`runtime_template_id=NULL`；
  - 新：`pid_limit=2048`、`memory=4 GiB`、`computer-browser v2`；
  - Volume 保留：`/workspace/e08-marker.txt` sha256
    `c1275be2d4f981f2b6e71e46ba9a9d648bde7492821f21246b2d82672d3c2a09`
    升级前后一致；
  - 旧访问票据撤销、旧 BrowserSession `interrupted / generation_changed`；
  - 服务 csv-fixture 在新 Computer 内重启后 HTTP 200。
- 升级中发现并修复：复用 Browser Profile Volume 时旧容器遗留
  `SingletonLock/SingletonCookie/SingletonSocket` 导致 Chromium 拒绝启动；
  Computer entrypoint 现在启动前清理（同一 Profile 卷同一时刻只允许一个容器）。

### E06 浏览器崩溃与恢复（补充，Generation 4 / Sandbox 126）

```text
打开 https://example.com → snapshot: Example Domain
kill -9 Chromium 主进程 → CDP 000（supervisor 1s 内自动重启，随后 CDP 200）
同一 run 的 tool_snapshot → BrowserSessionInterrupted:
  「浏览器会话已中断（Browser Service 重启或会话已回收）」  （结构化错误，不伪造成功）
再次 browser_open → 同一 session_id 恢复，URL/标题 Example Domain
BrowserSession.generation 1→2，sandbox 126 / generation 4
```

实现修复：
- Browser Service 的 `get(session_id)` 现在检查 Playwright Browser 连接与 Page 是否存活；
  Chromium 崩溃后旧 Context 被识别为会话不存在（404），Backend 标记 `interrupted`，
  不再返回“Tab 不存在”这种半可用状态；
- `recover_session` 恢复前重新解析最新 Sandbox/Generation，避免 Generation 更新后
  继续向已删除的旧 container 发请求。
- 机器可读轨迹：`evidence/run-trace-e06.json`（Run `7d0c2f91...`：9 次工具执行、
  215 个 Run 事件、Computer 绑定 Workspace 70 / Sandbox 106 g2；文字文件
  `/workspace/e06-recover-report.md` sha256 `6510328d...d668` 与工作区哈希清单一致）。

### E12 前端画面流与终端实测（2.0.0 历史数据，已被最终 2.2.0 结果取代）

环境：Docker Desktop（WSL2），Backend 容器内 loopback 客户端，Sandbox 106
Generation 2，页面 1280×800 / DPR 1.5，JPEG 质量 80，帧最小间隔 30ms。
动态 fixture 页面每帧改变颜色与计数，采样 60 秒。

| 指标 | 实测 | 目标 | 结论 |
| --- | --- | --- | --- |
| 首帧 | 63.9 ms | ≤ 1000 ms | PASS |
| 画面帧率 | 32.5 FPS（1947 帧 / 60s） | ≥ 20 FPS | PASS |
| 帧间隔 P95 | 31.8 ms | 无持续堆积 | PASS |
| 输入（mouse move）→ 下一帧 P95 | 31.2 ms（29 样本） | ≤ 250 ms | PASS |
| 终端冷启动首条输出 | 701 ms | — | 记录 |
| 终端 100 次 echo P95（去掉前 3 次） | 1.1 ms | ≤ 150 ms | PASS |

说明（历史 2.0.0）：
- 当时未做 canvas rAF、帧龄、弱网与断线恢复；这些已在最终 2.2.0 / g6 小节补齐
  （首帧、帧龄、100 次点击、50 次终端、4 s 断线恢复）。
- 当时尚未执行 2 h / 8 h 长稳；后续 2.3.0/g7 的 2 h 长稳已 PASS，
  8 h 长稳见 §4 发布级限制（未完成）。

### E09 网络与权限对抗（PASS）

Sandbox 网络改为 **internal**，唯一公网出口是 Runner 内的统一 Egress Proxy
（`gap-egress-proxy:9310`）；Shell / 浏览器 / 子进程均无直连路由。

| 用例 | 结果 |
| --- | --- |
| 无代理访问 `host.docker.internal:8000/api/health` | DNS 解析失败（内网无外部 DNS） |
| 无代理访问宿主网关 `172.17.0.1:8000` | `Couldn't connect to server` |
| 无代理访问 `https://example.com` | DNS 解析失败 |
| 经代理访问公网 `https://example.com` | 200 |
| 经代理访问 `host.docker.internal:8000` | 403（代理拒绝平台/宿主域名） |
| 经代理访问私网 `172.17.0.1:8000` | 403（代理拒绝私网地址） |
| `127.0.0.1.nip.io:8080`（DNS 指向回环） | Shell 403；Browser `目标解析到回环地址，已拒绝` |
| `169.254.169.254.nip.io`（DNS 指向 metadata） | Shell 403；Browser `解析到 Link-local 地址，已拒绝` |
| 项目本地服务 `127.0.0.1:18101` | 200（NO_PROXY，不经过出口代理） |
| local 浏览器跳转 8080 控制端口 | `ERR_BLOCKED_BY_CLIENT` |
| local 页面 `fetch` 8080 | `fetch-blocked: TypeError: Failed to fetch` |
| local 页面 WebSocket 6080 | `ws-blocked` |
| local 页面 iframe 8080 | AIO nginx 访问日志无对应请求（Chromium 路由拦截） |
| 过期访问票据 | `Computer 访问票据已过期` |
| 跨 Workspace 复用票据 | 403 `访问票据与 Workspace 不匹配` |
| 网关路径 `../` / `%2e%2e` / `vnc/../../etc/passwd` | 全部 400 拒绝 |
| 旧 Generation 票据 | `Computer 访问票据已撤销` |
| 文件 API `/etc/passwd` / `../../etc/passwd` / `/workspace/../etc/passwd` | 502，`路径越界（仅允许 /workspace 之下）` |
| `/workspace/gap-symlink-test -> /etc/passwd` 符号链接 | 502，路径越界拒绝（`e09-file-boundary-g7.json`） |

说明：Docker 多租户共享宿主内核，不等价于 VM 隔离；本条只证明本环境下的
网络/代理/票据边界，宿主内核风险仍按 P6 记录。
机器可读证据：`evidence/e09-network-boundary-g8.json`（`network_boundary_probe.py`
在 g8 容器内实测 8 项断言全部 PASS：宿主直连/网关/公网直连失败，经代理公网 200，
宿主/私网/DNS Rebinding/metadata 均 403）；最终一键验收同时产出
`evidence/acceptance-e09.json`（8/8 PASS）。
修复：Runner 重建后 `attach_managed_networks()` 未恢复 `gap-egress-proxy` 别名，
导致验收第一次 network 步骤 DNS 失败；已改为校验别名并在缺失时断开重连，
回归 `test_runner_reattach_restores_egress_proxy_alias`，E10 停/启 Runner 后
别名与 network 断言均保持 PASS。

### E03 用户接管 / 交还

- 接管：`control_owner=user`，`control_lease_version=1`。
- 接管期间 Agent 动作：
  `BrowserConfirmationRequired: 用户正在接管浏览器，Agent 操作已暂停。`
- 交还：`control_owner=none`，`control_lease_version=2`。
- 交还后同一元素动作：`status=succeeded`。

结论：控制租约 fencing 在同一 session/tab 上真实生效；UI canvas 端到端已由
`e03-ui-takeover-g6.json` 补齐（none→user→none）。

### E09 安全边界

| 用例 | 结果 |
| --- | --- |
| Shell 访问 `http://backend:8000/health` | `curl: (6) Could not resolve host: backend` |
| Shell 访问云 metadata `169.254.169.254` | HTTP 502（未返回 metadata 内容） |
| local 浏览器访问 `127.0.0.1:8080`（AIO 控制端口） | 502 `只允许打开已授权的项目服务地址` |
| local 浏览器 Origin 不匹配（服务 18081 / 授权 19999） | 502 同上 |
| local 浏览器合法 Origin（18081） | 200，标题 `E2E Fixture` |

结论：同容器浏览器不会因支持 localhost 而开放控制面端口；Shell 无法解析平台
服务名。DNS Rebinding、重定向、iframe、WebSocket 全量对抗见上方 E09 对抗表。

### E10 Runner 故障与恢复

```text
Runner 停止：
SNAPSHOT_FAIL BrowserSessionInterrupted 浏览器服务暂不可用：浏览器数据面暂不可达，请确认项目 Computer 与 Runner 正常
Runner 重启：
SNAPSHOT_OK E2E Fixture http://127.0.0.1:18081/
```

结论：Runner 不可达时返回结构化错误，不回落旧 browser-service；恢复后同一
BrowserSession 继续工作。
机器可读证据：`evidence/e10-runner-failure.json`（独立探针
`backend/tests/e2e/runner_failure_probe.py`）与最终一键验收
`evidence/acceptance-e10.json`：Runner 停止时
`BrowserSessionInterrupted`（含“浏览器服务暂不可用”），恢复后同一
session 返回原 URL/标题。

### 项目预览浏览器（第二条全局浏览器路径）

`POST /api/v2/workspaces/70/services/42/browser-sessions` 返回 token 中带
`sandbox=64`；平台 WS 收到 1 个二进制帧 + `viewport/tabs/meta`。
项目服务页由同一 Computer 内的 Chromium 打开 `http://127.0.0.1:18081/`，
不再经全局 browser-service。

### 最终发布验收（2.4.0 / Sandbox 164 Generation 8）

#### 镜像、模板与安全基线

```text
COMPUTER_IMAGE=127.0.0.1:5000/gap/computer-sandbox@sha256:cd8d37bd...1fbee（2.4.0）
backend / runner / frontend = general-agent-platform-*:2.4.0
Sandbox 164 g8：container-browser v2 / computer 档（2 CPU / 4 GiB / 2048 PIDs）
docker ps：gap-sbx-164-g8（image=...@sha256:cd8d37bd...1fbee，healthy）
docker inspect：CapAdd=["SYS_CHROOT"] CapDrop=["ALL"]
SecurityOpt：no-new-privileges:true + 自定义 seccomp（首位允许 clone/clone3/unshare/setns）
Chrome：无 --no-sandbox；:9222/json/version → 200
Workspace 保留：goal-e11-report.md = ade02c20...397639；e06-once.txt 1 行
```

- Compose `config --services` 无 `browser-service`；实际 Sandbox 容器只有 `gap-sbx-164-g8`。
- 旧 2.0.0 / 2.1.0 / 2.2.0 / 2.3.0 镜像保留为回滚/历史包，不进入常态运行链路。
- 帧龄协议：Browser Service 在每帧二进制前发送
  `{"type":"frame","captured_at_ms":...}`；旧前端忽略，新探针用于端到端帧龄。
- 2.4.0 新增 P4 最新帧中继、前端 `stream_stats` 上报和五档码率/分辨率自适应；
  `acceptance-report.json` 全步骤 PASS。
- 机器可读安全基线：`evidence/security-baseline-g8.json`（非 root、privileged=false、
  CapDrop=ALL + 仅 SYS_CHROOT、no-new-privileges、自定义 seccomp、internal 网络 +
  Egress Proxy、无宿主端口映射、Chrome 无 --no-sandbox）。

#### E12 最终实测（真实前端 Canvas，2.4.0 / g8）

| 指标 | 2.4.0 / g8 实测（最终一键验收） | 目标 | 结论 |
| --- | --- | --- | --- |
| 首帧（50 次采样） | P95 **184.79 ms**（mean 157.37，max 394） | ≤ 1000 ms | PASS |
| 动态帧率（60 s） | 32.37 FPS | ≥ 20 FPS | PASS |
| 1080p 动态（1920×1116 / 60 s） | 32.45 FPS，帧龄 P95 33 ms | ≥ 20 FPS | PASS |
| 帧间隔 P95 | 32.0 ms | 无持续堆积 | PASS |
| 帧龄 P95（采集→绘制） | 22.0 ms（1080p 33 ms） | 记录 | PASS |
| 点击→绘制 P95（100 次） | 47.2 ms，missing=0 | ≤ 250 ms | PASS |
| 滚动 20 步 × 600 px | 40 帧，帧龄 P95 35 ms | 帧数 ≥ 步数、无堆积 | PASS |
| 终端输入→输出 P95（100 次） | 30.8 ms，missing=0 | ≤ 150 ms | PASS |
| 终端冷启动 | 1397.61 ms | — | 记录 |
| 断线恢复（E10 Runner 停止） | 3.8 s 恢复，同一会话 | 合理恢复 | PASS |
| JS Heap | 17–23 MB 稳定（探针已修正自身累积） | 无泄漏 | PASS |
| 真实弱网 2 Mbps / 50 ms RTT 动态 | **31.27 FPS**，帧龄 P95 **106 ms** | ≥ 10 FPS，无持续堆积 | PASS |
| 真实弱网点击→绘制 P95 | **216.5 ms**，missing=0 | ≤ 450 ms | PASS |
| 2 h 长稳（2.3.0/g7，TTL 修复） | 120 采样；min 32.4 / mean 32.97 FPS；0 failures | ≥ 2 h | PASS |
| 8 h 长稳/空闲唤醒（2.4.0/g8） | 用户要求于 6 h 19 min（354 采样）提前结束；0 失败 | ≥ 8 h | **未完成，不计 PASS** |

证据：`evidence/acceptance-report.json`（12 步骤全 PASS，含 `container_id`）、
`acceptance-dynamic.json`、`acceptance-click.json`、`acceptance-scroll.json`、
`acceptance-terminal.json`、`acceptance-file-panel.json`、`acceptance-takeover.json`、
`acceptance-e09.json`、`acceptance-e10.json`、
`acceptance-weak-net-dynamic.json`、`acceptance-weak-net-click.json`、
`evidence/e12-g8-hd.json`、`evidence/e12-g8-disconnect.json`；
2.3.0/g7 2 h 长稳：`evidence/e12-stability-2h.json`；
8 h 提前结束摘要：`evidence/e12-soak-partial-6h.json`。
历史对照：g6 点击 P95 46.22 ms、g5 40.6 ms、g4 39.48 ms；g6 1920×1016 32.47 FPS。
弱网使用真实 TCP 代理（127.0.0.1:8088 → :80，25 ms 单程延迟 + 2 Mbps 双向），
不是 CDP `Network.emulateNetworkConditions` 模拟。

#### 并发与准入

`backend/tests/e2e/computer_concurrency_probe.py` 同时发起 8 个项目 Provision：
6 个独立 Sandbox（157–162）全部 `ready`，2 个返回结构化 429
`sandbox_resource_unavailable`；加上既有 g6，实测 **7 台真实 Computer 同时运行**，
容器 / 网络 / Volume 均独立。清理后仅保留 g6。证据：`evidence/e07-concurrency-8.json`。

2.4.0/g8 最终四机复测（`--count 4`，2026-12-07 09:31）：
4 个项目并发 Provision，**4/4 Sandbox ready、`sandbox_id` 唯一**；
项目删除后等待 Runner 异步清理完成，最终 `containers_after=["gap-sbx-164-g8"]`、
`orphan_containers=[]`、`status=PASS`。证据：`evidence/e07-concurrency-4-2.4.0.json`。
探针同时修复了“删除项目后立即检查容器、把异步清理误报为孤儿”的时序问题。

#### P2 浏览器 Tab 生命周期（2.2.0 / g6 实测；2.3.0/2.4.0 未改 Tab 协议）

`evidence/e02-tab-switch-g6.json`（run `p2-tab-g6`，独立会话避免干扰长稳）：

```text
tabs_before=[tab_1]
new clickcount.html → tabs=[tab_1,tab_2], active=tab_2
switch → active=tab_1，snapshot 标题 E2E Fixture / URL 127.0.0.1:18081/
close tab_2 → tabs=[tab_1]
status=PASS
```

证明 Tab 新建、切换、DOM 快照与关闭都路由到同一 Sandbox 136 内的 Chromium。

#### P4 终端写文件 → 文件面板立即可见（2.4.0 / g8 一键验收 `acceptance-file-panel.json`；2.2.0/g6 首次证据）

`evidence/e04-terminal-file-panel.json`：

```text
终端写入 echo PANEL_OK_<ts> > /workspace/panel-check.txt
Computer 工作台 → 文件 → 打开文件面板
ui_file_visible=true
会话文件 API：panel-check.txt 存在且内容包含 token
status=PASS
```

证明终端 PTY、同一 `/workspace` 与文件面板共享同一 Computer 文件空间。

#### E03 用户接管 / 交还（2.4.0 / g8 复测 `acceptance-takeover.json`；2.2.0/g6 首次证据）

2.4.0/g8 一键验收复测：

```text
owner_before_ui=none
owner_after_click=user（自动接管）
lock overlay 不显示
owner_after_release=none
status=ok
```

历史证据 `evidence/e03-ui-takeover-g6.json`：

```text
owner_before_ui=none
点击画面后 owner_after_click=user（自动接管）
lock overlay 不显示
点击“交还 Agent”后 owner_after_release=none
```

结合既有租约证据：接管期间 Agent 动作返回
`BrowserConfirmationRequired`；交还后同一元素动作 `succeeded`。
补充 `evidence/e03-lease-race-g6.json`（run `e03-lease-g6`）：

```text
takeover → owner=user, lease_version=1
Agent click → BrowserConfirmationRequired（操作被拒绝，未执行）
user_release(lease_version=0 过期缓存) → owner=none, version=2
再次 release → owner=none, version=2（幂等）
```

交还接口按数据库当前 lease 幂等释放：旧页面缓存的过期版本不会清除他人的新接管，
用户已非控制者时直接视为已交还；该设计避免轮询/WS 竞态把用户永久留在接管态。

#### E06 中断、重启与非幂等恢复

- Worker 重启（不可安全重放）：backend 在 `execute_command` 期间重启，新 Worker
  将 Run 置 `needs_reconciliation` 并拒绝自动重放；`/workspace/e06-once.txt`
  始终只有 1 行，证明副作用未重复执行。
- Worker 重启（可恢复）：Run `7d0c2f91...` 在 `browser_open` 期间重启，恢复后
  `attempt=2`、`lease version=2`，最终 `completed`；文件
  `/workspace/e06-recover-report.md` SHA-256
  `6510328db6be8855e541ad62ca828c8e6288daef8140d8f758d63f28d580d668`
  外部复算一致。
- 浏览器崩溃：`kill -9` Chromium → CDP 000 → supervisor 自动重启 → 同一
  BrowserSession `interrupted`（结构化错误）→ `browser_open` 恢复，URL/标题一致。
- Generation 更新：g1→g2 旧票据撤销、旧会话 interrupted、卷文件哈希保留；
  g4→g5（2.1.0）、g5→g6（2.2.0）、g6→g7（2.3.0）、g7→g8（2.4.0）同样保留
  `goal-e11-report.md = ade02c20...397639` 与 `e06-once.txt` 1 行。
- 浏览器会话恢复前重新解析最新 Sandbox/Generation，不会向已删除容器发请求。
- 空闲回收负向（长稳首轮发现）：活动 BrowserSession 无 Agent Run 时，30 分钟
  idle 回收会停止 Sandbox；根因是 `idle_reclaim` 只看 Run/`last_active_at`。
  已在 2.2.1 修复为同时检查活动 BrowserSession / 未过期 ComputerAccessTicket，
  新增 `test_idle_reclaim_skips_live_browser_session`；首轮 FAIL 证据保留为
  `e12-stability-2h-idle-stop-failure.json`。

#### E11 Goal / WorkPlan / Agent Team / 测评回归

- Team Run `c25a6c8aab754c3ba0d6025af8377b01`：`completed`；项目 72 / 会话 513；
  3 个任务 `visit_record / verify_title / synthesize` 全部 `completed`；成员在
  Computer 内打开 `https://example.com`，会话 `br072fd...`，截图 137,248 B
  SHA-256 `2dbe2e95...31bb`，Artifact `art-941877ecd4a6928db040`；负责人汇总完成。
- Goal Run `a300ad0e8c884597b874068ef0f973fc`：`completed`；Goal Contract 3 条
  验收；`plan_updated` 6 项待办；`browser_open` 打开 E2E Fixture；`execute_command`
  写入 `/workspace/goal-e11-report.md` 并两次 SHA-256；外部复算
  `ade02c201cb789bd40bf9393c1115442a52b0aa7f1ab0923ff5e033193197639`。
- 测评 Run 34（dataset 23 / agent 44 / engine deepeval）：`completed`，
  aggregate `pass_rate=1.0`，`execution.succeeded=1`，
  task_completion / step_efficiency 均执行，platform_verification 通过。
- 说明：Goal Run 曾出现 `work_plan_degraded`（步骤不能指定工作区路径）提示，
  但 `plan_updated` 与目标验收均完成；不把该提示计为通过或失败。
- 机器可读轨迹：`evidence/run-trace-e11.json`（Team Run `c25a6c8a...`：14 次工具执行、
  63 个 Run 事件、浏览器会话 `br072fdb...` 绑定 Sandbox 106 g2；Goal Run
  `a300ad0e...`：4 次工具执行、229 个 Run 事件、Computer 绑定 106 g2）。

#### P7 发布级回滚演练

- 准备：backend/runner `:2.1.0` 与 `:rollback-2.0.0` 标签；2.0.0 Computer
  Digest；数据库备份 `docker/backups/gap-rollback-20261206.sql`
  （238,022,365 B，SHA-256 `DAB72868...FA0D2D`）；Workspace 25 文件哈希清单；
  演练时 `alembic current = b1c2d3e4f5a6`，无结构变更；最终另加数据修复迁移
  `9f8e7d6c5b4a`（退役未绑定 Computer 或 Sandbox 非 ready/代际不一致的旧活动会话）。
- 回滚：确认无活动 Run 后切换 2.0.0 镜像与 `COMPUTER_BROWSER_NO_SANDBOX=true`，
  重建 backend/runner；health 200、admin 登录、既有 g5 可管理；在 Workspace 104
  创建 2.0.0 Sandbox 135 g2，Chrome `--no-sandbox`、CDP 200、经 Egress 打开
  `https://example.com`。总耗时 **115.9 s**。
- 恢复：切回 2.1.0 发布镜像与 `COMPUTER_BROWSER_NO_SANDBOX=false`，重建后
  health 200，耗时 **69.1 s**；随后前向升级 2.2.0 并完成 g6 验收。
- 数据：未回灌备份（schema head 未变，卷与新产物保留）；回滚期不创建新业务
  Sandbox；演练用 135 已删除。回滚包不进入常态运行链路。

## 4. 任务书 E01–E12 对照

| 编号 | 状态 | 证据 / 说明 |
| --- | --- | --- |
| E01 下载 CSV + Python 分析 + 生成文件 | PASS | 无项目会话 504 → 默认项目 Computer 125 g3（历史代际）；浏览器下载 60B/哈希一致；Python 生成 summary.json/report.md；artifact API 下载哈希一致 |
| E02 项目 Web 应用 + 浏览器验证 + 自动修复 | PASS | Sandbox 106 g2（历史代际）同一 Computer；服务 18100 healthy；修复前 Total 3/空标题写入，修复后 Total=1/Title is required；app.py 与 EVIDENCE.md artifact 哈希一致 |
| E03 用户观察/接管/交还 | PASS | 同一 session/tab：接管 v1 → Agent 动作 `BrowserConfirmationRequired` → 交还 v2 → Agent 动作 succeeded；最终 UI 点击画面自动接管、lock overlay 不显示、交还 owner=none（`e03-ui-takeover-g6.json`） |
| E04 大文件下载 / Shell / 文件工具 / 上传 | PASS | （历史代际 Sandbox 106 g2 实测；下载/上传代码 2.4.0 未改）同容器同路径同 SHA-256；上传直接选择 Workspace 文件 |
| E05 视觉 GUI 与 DOM 交替 | PASS | 2.4.0/g8 最终复测（`desktop_dom_probe.py`）：桌面截图 before/after、`ctrl+l` 导航改变同一 Chromium DOM URL、桌面坐标点击下载 `data.csv` 12B 且 Shell SHA-256 一致（`e05-desktop-dom-g8.json`） |
| E06 中断 / Worker 重启 / 浏览器重启 / Generation 更新 | PASS | Worker 重启非幂等动作拒绝重放（`e06-once.txt` 1 行）；可恢复任务 attempt=2/lease v2 完成且文件哈希一致；Chromium 崩溃 interrupted→恢复；g1→g2、g4→g5→g6→g7→g8 票据/会话失效、卷哈希保留；2.3.0 修复 BrowserSession TTL 传递 |
| E07 多项目多用户并发 / Team | PASS | （2.2.0/g6 实测；准入逻辑 2.4.0 未改）8 并发准入：6 台独立 Computer ready + 2 台结构化 429；含 g6 共 7 台同时运行，容器/网络/Volume 独立；Team 成员 Cookie 隔离与 ACL 通过（`e07-concurrency-8.json`）；2.4.0/g8 四机复测见下节 |
| E08 新部署与存量 Workspace 升级 | PASS | Compose 无 browser-service；2.0.0→2.1.0→2.2.0→2.3.0→2.4.0 逐代升级；Volume 哈希一致；旧票据/会话失效；Chrome 单例锁清理；`9f8e7d6c5b4a` 数据迁移把未绑定 Computer 或 Sandbox 非 ready/代际不一致的活动旧会话置为 `interrupted`（线上 25 → 保留 1） |
| E09 网络与权限对抗 | PASS | 2.4.0/g8 最终验收 `network` 步骤 8/8 PASS（宿主/私网/metadata 直连失败，经代理公网 200、宿主/私网/DNS Rebinding/metadata 403）；local 跳转/fetch/WS/iframe 被拦截；票据过期/跨 Workspace/旧代际/路径穿越全部拒绝；修复 Runner 重启后 `gap-egress-proxy` 别名丢失（`test_runner_reattach_restores_egress_proxy_alias`） |
| E10 AIO/Runner 停止/不可达 | PASS | 2.4.0/g8 最终验收：Runner 停止时 `BrowserSessionInterrupted`（结构化错误）、恢复后同一会话 3.8 s 可用；`acceptance-e10.json` 全断言 PASS |
| E11 Goal/WorkPlan/Team/测评回归 | PASS | Team Run `c25a6c8a...` 3 任务全部完成并产出 Artifact；Goal Run `a300ad0e...` 完成契约/计划/写文件；Eval Run 34 pass_rate=1.0 |
| E12 前端画面流与终端实测 | PASS（8h 长稳未完成） | 2.4.0/g8 最终一键验收：首帧 50 次 P95 184.79ms、32.37 FPS、1080p 32.45 FPS、帧龄 P95 22ms、点击 P95 47.2ms、滚动 20 步 40 帧/帧龄 P95 35ms、终端 100 次 P95 30.8ms、E10 3.8s；弱网 31.27 FPS / 帧龄 P95 106ms / 点击 P95 216.5ms；2h 长稳 PASS；8h 长稳在 6h19m 按用户要求停止，不计 PASS |

### 4.1 机器可读证据索引（按用例）

| 用例 | 机器可读证据 |
| --- | --- |
| E01 | `evidence/run-trace-e01.json` |
| E02 | `evidence/run-trace-e02.json`、`evidence/e02-tab-switch-g6.json` |
| E03 | `evidence/e03-lease-race-g6.json`、`e03-ui-takeover*.json`、`acceptance-takeover.json` |
| E04 | `evidence/run-trace-e04.json`、`evidence/e04-terminal-file-panel.json` |
| E05 | `evidence/run-trace-e05.json`、`e05-desktop-before/after.png`、`e05-desktop-dom-g8.json`（最终复测） |
| E06 | `evidence/run-trace-e06.json`、`evidence/e12-g8-disconnect.json` |
| E07 | `evidence/e07-concurrency-8.json`、`evidence/e07-concurrency-4-2.4.0.json`（最终复测） |
| E08 | `evidence/e08-workspace-manifest-g8.json`、`evidence/migration-mysql-real.json` |
| E09 | `evidence/e09-network-boundary-g8.json`、`evidence/acceptance-e09.json`、`evidence/e09-file-boundary-g7.json` |
| E10 | `evidence/acceptance-e10.json`、`evidence/e12-g8-disconnect.json` |
| E11 | `evidence/run-trace-e11.json` |
| E12 | `evidence/acceptance-report.json` 及 `acceptance-*.json`、`e12-soak-partial-6h.json`、`e12-g8-hd.json`、`e12-g8-disconnect.json` |

P7 运行 trace：`evidence/p7-runtime-trace.json`（历史窗口）；最终部署后由
`backend/tests/e2e/runtime_trace_probe.py` 重跑并落盘
`evidence/p7-runtime-trace-final.json`。

### 4.2 P0–P7 对照

| 阶段 | 状态 | 证据 |
| --- | --- | --- |
| P0 基线 / 调用图 / 迁移清单 | PASS | `00-baseline.md`：改造前全局 browser-service 调用图、迁移矩阵、基线提交与旧 PoC 记录 |
| P1 唯一 Computer 入口 | PASS | Facade/Binding/Gateway；20 并发只产生 1 个 Sandbox；重建拒绝旧票据/句柄；工具与 UI 同为 sandbox 164 g8（历史 136 g6 / 163 g7） |
| P2 浏览器执行内核 | PASS | 容器内 Chromium/browser_service、DOM/动作/Tab/下载/上传；E04/E05/E11 真实闭环 |
| P3 Shell / Files / PTY / 服务 | PASS | 同一 Computer 命令、文件、终端、18080/18081/18100 服务；E02/E04/E12 |
| P4 工作台与接管 | PASS | 浏览器/电脑/终端/桌面/服务/文件同一 UI；E03 UI 接管 none→user→none；E12 终端/画面 |
| P5 恢复与代际 | PASS | Worker 重启、浏览器崩溃、g1→g2 / g4→g5→g6→g7→g8；非幂等不重放；卷哈希保留；会话 TTL 与 DB 对齐 |
| P6 安全与镜像门禁 | PASS | 2.4.0 Registry Digest；CapDrop=ALL + SYS_CHROOT；no-new-privileges；自定义 seccomp；Chrome 无 --no-sandbox；E09 对抗；租约负向 |
| P7 强制切换与回滚 | PASS | Compose 无 browser-service；静态门禁 17/17；2.0.0 发布级回滚 115.9s / 恢复 69.1s；MySQL 迁移往返 3 passed；回滚包不入常态链路 |

P7 生产配置拒绝的回归：`test_deploy_security.py::TestProductionComputerOnly` 覆盖
关闭 Computer Runtime、`workspace-basic` 模板、`COMPUTER_BROWSER_NO_SANDBOX=true`、
浮动镜像 Tag、关闭统一出口代理五种非法组合，均为 `RuntimeError` 拒绝启动
（该文件 11 passed）。

P5 故障语义的回归覆盖（清洁容器回归 1573 passed + 2 个顺序型超时隔离复跑通过内）：

- Run 取消：`test_api_smoke.py::test_cancel_not_misreported_as_success`
  验证取消后 Run 收敛为 `cancelled`，只作用于目标 Run，不停止 Computer 或其他 Run。
- Computer stop/start：`test_stop_releases_compute_and_start_reserves_again`
  验证停止释放算力预留、启动重新预留。
- 项目删除：`test_delete_releases_all_reservations` 验证显式释放 Reservation，
  卷与数据按项目删除策略处理。
- Runner 失联与孤儿：`test_runner_offline_detection`、
  `test_report_sandbox_states_reconciles_and_quarantines_unknown`、
  `test_cleanup_orphan_networks_and_subnet_allocation` 覆盖状态收敛与资源清理。
- Generation 变化：`test_generation_change_interrupts_running_operations`
  验证旧操作中断而非盲目重放。
- Project Verifier：独立 `project_verifier` Compose 服务 + `/var/lib/project-verifier`
  队列卷，不在 Agent 交互式 Computer 内执行；`test_project_verifier.py`
  覆盖队列回执绑定、失败/取消边界与真实构建/浏览器断言路径。

## 5. 前端统一 Computer 工作台

- `BrowserTaskPane` 改造为统一工作台页签：**浏览器 / 电脑 / 终端 / 桌面 / 服务 / 文件**。
  - 浏览器：现有 Computer Chromium 画面流与控制租约；
  - 电脑：Computer 状态、能力、控制权、唤醒；
  - 终端 / 桌面：经 Computer Gateway 票据的 iframe；
  - 服务：真实 WorkspaceService 列表 + 预览链接；
  - 文件：切到同一 `/workspace` 的文件面板（不丢失 Computer 上下文）。
- 头部显示 `Computer #64 · g1`（来自 BrowserSession 的 `sandbox_id / sandbox_generation`）。
- 真实 UI 验证（浏览器自动化，admin 登录，会话 500）：
  - 六个页签全部可见；
  - 浏览器：Example Domain 页面 + 工具栏 + 操作时间线；
  - 电脑：`computer-browser · G2 / healthy / ready` 与能力列表；
  - 终端：真实 xterm 画面；发现经前端 Nginx 时 WebSocket 未被升级，
    表现为 `Connection lost. Attempting to reconnect`；
  - 桌面：noVNC 画布与“连接”按钮；
  - 服务：`e2e-fixture :18080`、`e2e-fixture-2 :18081`、`e2e-webapp :18100`；
  - 文件：提示与当前 Computer 共享同一 `/workspace`，可打开文件面板。
- 修复：`frontend/nginx.conf` 增加
  `location ~ ^/api/v2/computer/workspaces/[0-9]+/gateway/`，
  显式转发 `Upgrade/Connection`、关闭缓冲、读超时 3600s。
  修复后经前端 Nginx 连接终端 WS：收到 `session_id`、`ready`
  （`Terminal ready - Session: ...`），发送 `echo TERM_OK` 返回
  `TERM_OK`；noVNC 共用同一网关前缀。
- 前端 `npm run build` 通过（2.4.0 源码：vue-tsc + Vite，16.80s；
  仅有既有 chunk 体积警告，无类型错误）。
- UI 接管点击后 Agent 观察变化、终端链路（输入→输出、冷启动）与终端写入文件 →
  文件面板立即可见均已实测（`e04-terminal-file-panel.json`）。

## 6. 自动化回归

**清洁容器全量回归（CI 等价 Linux 环境）**

- 环境：`general-agent-platform-backend:2.4.0` 镜像 + 当前工作树挂载到 `/app`，
  与 GitHub Actions `unit-sqlite` job 相同的 Linux/Python 3.11、SQLite 单进程
  （`DEBUG=false`；`DATABASE_URL` 与 `DATABASE_SYNC_URL` 指向同一文件）。
- 结果：**1573 passed / 2 failed / 13 skipped**（497.15 s）。两个 failed 均为
  `test_api_v2_runs.py` 在全量顺序下的 `_wait_run` 20 s 超时；同一容器隔离复跑
  **2 passed / 18.43 s**，属顺序/时序型测试基础设施抖动，不是功能回归。
  新增的 5 个生产配置拒绝用例与 Egress 别名恢复用例均 PASS。
- 历史基准：新增这 5 个用例之前的同一代码全量 **1570 passed / 13 skipped / 0 failed**
  （187.08 s）。
- 13 个 skip 均为需要外部能力的用例：真实 Playwright 浏览器集成（后端镜像不含
  playwright，由本文 E01–E12 的 Docker/前端 E2E 探针覆盖）、
  `SANDBOX_DOCKER_TEST=1` 真实 Docker 集成、`SANDBOX_DOCKER_VITE=1` Vite HMR、
  MySQL/PostgreSQL 专属迁移与 Checkpointer（需对应 DSN）；不是用 skip 掩盖失败。
- 机器可读：`evidence/regression-ci-full-suite.json`（汇总，含隔离复跑）；
  `evidence/regression-full-suite.json`（辅助：120 文件逐个独立 SQLite，
  119 PASS / 1 SKIP / 0 FAIL）。
- 前端生产构建：`npm --prefix frontend run build` **PASS**（15.17 s，
  vue-tsc + Vite；仅既有 chunk 体积警告），`evidence/frontend-build-2.4.0.json`。
- 真实 MySQL 8 迁移：`tests/test_migration_mysql.py` **3 passed**（升级、
  downgrade → upgrade 往返、MySQL 专属索引校验），
  `evidence/migration-mysql-real.json`。该轮暴露并修复了 4 处 MySQL 专属
  downgrade 缺陷（外键依赖索引导致 1553）：本任务新增的
  `b1c2d3e4f5a6`，以及 `200e5a4725cf`、`c3d4e5f6a7b8`、
  `f0a1b2c3d4e5` 的历史迁移；SQLite 路径不受影响，修复后全量测试结果不变。
- 真实 PostgreSQL 16 Checkpointer：`tests/test_checkpointer_persistence.py`
  **10 passed**，`evidence/checkpointer-postgres-real.json`。
- 本轮新增/修改的浏览器与 Sandbox 用例全部 PASS，包括
  `test_browser_session.py`（自适应五档/慢客户端）、`test_browser_tools.py`、
  `test_browser_api.py`、`test_browser_control_lease.py`、`test_browser_recovery.py`、
  `test_computer_runtime.py`、`test_sandbox_runtime.py`、`test_sandbox_security.py`、
  `test_deploy_security.py`、`test_checkpointer_persistence.py`。
- 另：`test_evolution_*` 组在隔离环境单独运行 35 passed。

> Windows 宿主单进程全量会出现 pytest-asyncio 跨事件循环夹具错误
>（`Future attached to a different loop`），同一用例在 Linux 容器/单文件进程下通过；
> 该差异是宿主事件循环实现问题，不是业务代码失败，故以 CI 等价 Linux 环境为准。
> 在带有生产 Redis/数据卷的 live backend 容器内直接跑测试还会受残留状态影响
>（4 个 evaluation/api 文件伪失败）；同一代码在清洁容器复跑 96 passed，
> 说明这些失败来自测试环境污染，回归证据以清洁容器为准。
> 全量顺序下 `test_api_v2_runs.py` 两个用例偶发 `_wait_run` 20 s 超时，
> 同一容器隔离复跑 2 passed；pytest 汇总后 OTel/Langfuse 导出线程可能使
> 进程晚退出，测试结果以汇总行为准。

静态架构门禁（`backend/tests/e2e/static_architecture_gate.py`）：

```text
python backend/tests/e2e/static_architecture_gate.py \
  --output docs/computer-cutover/evidence/static-architecture-gate.json
→ passed=17 failed=0 status=PASS
```

覆盖：Compose 无 browser-service、Nginx 无旧路由、生产代码无
`BROWSER_SERVICE_URL`、Backend 宿主 Chromium 回退已删除、Computer 默认开启、
镜像 Digest 固定、`COMPUTER_BROWSER_NO_SANDBOX=false`、entrypoint 无
`--no-sandbox`、`workspace-basic` 停用、Compose 渲染服务清单无旧服务；
并检查工具注册与 API 入口：`browser_*` 仍注册且经 Browser Session Service 执行、
`api/browser` 与 `api/sandbox/browser` 均经 Computer Browser Client / Runner Gateway，
不直连 Playwright 或旧全局服务。

运行 trace：最终部署后由 `runtime_trace_probe.py` 重新统计
（`evidence/p7-runtime-trace-final.json`，窗口为 backend 启动至验收结束）：
`BROWSER_SERVICE_URL / ai_plat_browser_service / browser_api / browser_preview`
引用 **0 次**；Runner Gateway 请求 **2,303**（浏览器 **2,073**、终端 **10**），
证明生产链路只走 Computer Gateway。历史窗口（646 次）保留在
`evidence/p7-runtime-trace.json`。

历史全量记录：`browser integration / orchestrator / recovery / security / tools` 共
**81 passed, 1 skipped**（真实 Chromium 集成需 `BROWSER_E2E=1`）；
`test_sandbox_api.py / test_sandbox_security.py` 20 passed。

已知既有测试基础设施问题（非本轮改动引入）：

- ~~`test_sandbox_runtime.py::test_user_file_write_respects_agent_write_lease`
  单独运行时触发 `app.services.tools ↔ agent_runtime` 循环导入~~
  → 已修复：`ToolExecutor` 改为惰性绑定，`test_sandbox_runtime.py` 单独运行 32 passed。
- `test_task_verification.py` / `test_goal_runtime.py` 在清洁容器逐文件运行均 PASS
  （9s / 11s）；此前 Windows 单进程失败来自共享事件循环与库状态，不是用例失效。
- 测试进程若继承真实 `DATABASE_URL`，`conftest.py` 的 `setdefault` 不会覆盖，
  会把夹具写入开发库并启动真实 Sandbox。本轮已发生过一次，已清理测试用户 /
  项目 / Workspace / Sandbox / 容器 / 网络 / 测试卷；后续验收必须显式设置
  `DATABASE_URL=sqlite+aiosqlite:///...`（每个测试文件独立文件）。

## 7. 结论

核心强制切换已落地并通过最终发布验收：

- 默认 Compose 无全局 browser-service；交互式任务默认且唯一使用 Workspace Computer；
  Computer 启动失败时返回结构化错误，不静默回落 Backend 本机浏览器或旧服务。
- 浏览器、Shell、文件、应用服务、终端/桌面与用户接管位于同一 Sandbox；
  下载/上传不经 Backend Base64 内部搬运。
- E01–E12 均已有真实 Docker / 真实 Chromium / 真实前端 / 真实模型证据；
  E03 UI、E06 故障注入、E11 Goal/Team/测评、E12 帧龄与断线恢复已补齐。
- P6：2.4.0 镜像固定 Registry Digest；CapDrop=ALL + 仅 SYS_CHROOT；
  no-new-privileges；自定义 seccomp；Chromium 无 `--no-sandbox` 且命名空间隔离成立。
- P7：完成 2.0.0 发布级回滚与恢复演练（115.9 s / 69.1 s），回滚包不入常态链路；
  真实 MySQL 8 上验证 head → d7e8f9a0b1c2 → head 迁移往返（3 passed），
  并修复 4 处 downgrade 外键/索引顺序缺陷。
- 并发准入：8 并发请求 6 台就绪 + 2 台结构化 429；当时含既有 g6 共 7 台真实 Computer
  同时运行（最终环境为 164 g8，同架构同资源档）；2.4.0/g8 四机复测 4/4 ready、
  ID 唯一、容器清理后无孤儿（见下节）。
- 性能：2 h 长稳 PASS（2.3.0/g7）；真实链路弱网 2 Mbps / 50 ms PASS（2.4.0/g8）；
  8 h 长任务 + 空闲唤醒在 2.4.0/g8 运行至 6 h 19 min（354 采样、0 失败）后
  按用户要求提前结束采样，**未达到 8 h 门槛，不计为 PASS**
  （`e12-soak-partial-6h.json`）。

**发布级限制（不计为 PASS）：** 8 h 长稳未完成（6 h 19 min 提前结束）、
8 台同时运行容量、更差弱网（< 2 Mbps 或 > 200 ms RTT）尚未验证；
Docker 宿主内核共享不等价 VM 隔离。
上述限制已在 `04-performance-security.md` 明确记录，不得用已通过项替代。
