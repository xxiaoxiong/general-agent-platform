# Agent 桌面 Computer Use（工具级）与共享桌面验证

> 对应任务书 §4.2「Agent 通过 Computer Use 操作桌面」、§7.5「用户接管」、
> §12.1 第 5 项「Agent Computer Use 与用户 VNC 共享桌面状态」。
>
> 结论：**工具级通过（真实容器）**。Agent 已可通过平台工具截取完整桌面并执行
> 白名单键鼠操作；键鼠输入与用户 noVNC 看到的是同一个 X11 桌面（`:99`）和同一个
> Chromium 页面。完整 Computer Use Worker（视觉规划闭环）尚未接入，因此不把
> 「端到端自主 Computer Use Agent」标记为通过。

## 1. 背景与约束

- AIO 1.11.0 OpenAPI（123 paths）**没有**桌面输入 / Computer Use API，只有
  `/v1/browser/screenshot` 等浏览器级接口；桌面输入必须由平台自行实现。
- 定制镜像 `gap/computer-sandbox:1.0.0` 内已包含 `xdotool`、ImageMagick
  `import` / `convert`，且 Chromium、Xvnc、noVNC 共用 `DISPLAY=:99`。
- 因此第一阶段采用「平台白名单命令 + AIO `v1/bash/exec`」实现桌面操作，
  不新增常驻 Worker 进程，也不把 xdotool 暴露给模型自由拼接。

## 2. 实现

### 2.1 Desktop Adapter（`backend/app/services/computer_runtime/desktop_adapter.py`）

| 方法 | 行为 |
|---|---|
| `build_action_command(...)` | 只接受 `click / double_click / move / type / key / scroll` 六种动作；坐标/按键/数量全部做范围与字符校验；文本经 `shlex.quote`；**不允许调用方传入任意 shell** |
| `screenshot(sandbox_id)` | `DISPLAY=:99 import -window root png:- \| base64 -w0`；校验 PNG magic 与 base64，返回 `mime / image_base64 / bytes / source=computer_desktop` |
| `action(sandbox_id, action, **params)` | 生成白名单命令并经 AIO exec 执行；`exit_code != 0` 视为失败 |
| `status(sandbox_id)` | 沿用 noVNC 页面探测（`vnc_index`）作为 Desktop 健康判定 |

命令形态（真实生成结果）：

```text
DISPLAY=:99 xdotool mousemove --sync 60 147 click 1
DISPLAY=:99 xdotool type --delay 20 -- DESKTOP_OK
DISPLAY=:99 xdotool key --clearmodifiers ctrl+c
DISPLAY=:99 xdotool mousemove --sync 100 200 click --repeat 3 5
```

约束：坐标 `0..10000`；鼠标键 `1..3`；滚轮次数 `1..20`；按键仅
`[A-Za-z0-9+_-]`；文本 1..2000 字符且禁止 `NUL / LF / CR`。

### 2.2 Facade 与权限

- `ComputerRuntimeFacade.desktop_screenshot`：`ensure_ready(capability="desktop")`
  后执行；只读。
- `ComputerRuntimeFacade.desktop_action`：`ensure_ready(capability="desktop")`
  + `control_lease.ensure_agent_input_allowed`；**用户接管租约未过期时直接抛
  `ComputerControlConflict`，Agent 不争抢输入**（任务书 §7.5）。
- 能力门禁：仅 `computer-full` 模板声明 `desktop`；`workspace-basic` /
  `computer-browser` 调用会被 `ComputerNotReady` 拒绝。

### 2.3 API（`backend/app/api/computer.py`）

| 方法 | 路径 | 权限 | 说明 |
|---|---|---|---|
| POST | `/api/v2/computer/workspaces/{id}/desktop/screenshot` | viewer | 返回 PNG base64 与字节数 |
| POST | `/api/v2/computer/workspaces/{id}/desktop/actions` | operator | 白名单动作；请求体字段受 Pydantic 约束 |

容器端口不暴露：截图与操作都经 Runner Gateway / AIO 内部端口完成，前端只接触
平台 API。

### 2.4 Agent 工具（`backend/app/services/tools/sandbox_tools.py`）

| 工具 | 风险登记 | 说明 |
|---|---|---|
| `computer_desktop_screenshot` | READ（只读、可安全重试） | 保存为平台交付物，返回路径 / 大小 / SHA256；图片不进入模型上下文（与 `browser_screenshot` 一致） |
| `computer_desktop_action` | WRITE（不可幂等、禁止自动重试） | 参数与 API 一致；用户接管期间失败 |

未登记工具默认拒绝（`policy.py`），两个工具均已在启动时显式登记。

## 3. 真实容器验证

环境：`gap/computer-sandbox:1.0.0`，容器名 `gap-desk`，`hardened` 档位
（非 root gem(1000)、CapDrop=ALL、no-new-privileges、默认 seccomp），
AIO 端口仅绑定 `127.0.0.1`。脚本直接调用与生产相同的
`build_action_command`，经 `v1/bash/exec` 执行，并用 CDP 读回页面状态。

原始结果（2026-12-04 复跑）：

```json
{
  "cdp": true,
  "inner": {"w": 1280, "h": 937},
  "window_id": "6291459",
  "geometry": {
    "WINDOW": "6291459", "X": "0", "Y": "0",
    "WIDTH": "1280", "HEIGHT": "1024", "SCREEN": "0"
  },
  "click_cmd": "DISPLAY=:99 xdotool mousemove --sync 60 147 click 1",
  "click": 0,
  "type": 0,
  "value": "DESKTOP_OK",
  "screenshot": {"width": 1280, "height": 1024, "bytes": 24247, "png": true}
}
```

验证链路：

1. CDP 连接项目内 Chromium，导航 `https://example.com`，注入聚焦输入框；
2. 通过真实 `build_action_command("click", x=60, y=147)` 点击页面输入框，
   `xdotool` 退出码 0；
3. 通过真实 `build_action_command("type", text="DESKTOP_OK")` 输入，
   退出码 0；
4. **CDP 读回输入框值 = `DESKTOP_OK`**，证明桌面键鼠事件进入同一 Chromium
   页面（不是另一个浏览器实例）；
5. `import -window root` 截取整屏成功，PNG 1280×1024、24247 bytes。

补充：`test_desktop_action_blocked_while_user_controls` 覆盖用户接管时 Facade
拒绝 Agent 输入；`test_desktop_action_command_whitelist` 覆盖六种动作的命令
生成与非法参数拒绝。

## 4. 与 noVNC 的共享关系

- Xvnc 与 Chromium 同处 `:99`；Agent 的 `xdotool` 事件与用户 noVNC 的
  键鼠事件写入同一个 X Server，因此双方看到同一窗口、同一页面、同一滚动位置。
- 用户接管由 `computer_control_leases` Fencing 协调：接管后 Agent 桌面工具
  被拒绝；交还或租约过期后恢复。
- 截图是整屏（1280×1024），页面 viewport 为 1280×937（浏览器 chrome 占用
  顶部 87px）。Agent 使用截图定位时必须以整屏像素为准。

## 5. 未完成 / 边界

1. **完整 Computer Use Worker 未接入**：当前是「截图 + 白名单动作」工具，
   没有视觉模型驱动的观察-规划-执行闭环，也没有动作前后自动校验。
2. 动作集有限：无拖拽（drag）、无剪贴板、无多显示器、无窗口管理 API；
   双击固定 100ms 间隔。
3. 平台 API 返回整屏 PNG base64；Agent 工具将其保存为交付物（不把图片放入
   模型上下文）。未做 JPEG/缩放/区域裁剪，大分辨率下传输体积会增大。
4. 未做桌面输入的性能指标（输入到画面变化延迟）；现有性能数据来自 CDP
   点击与终端，不等价 noVNC 画面链路。
5. 未做用户接管 → Agent 恢复的端到端浏览器 UI 联调（后端租约逻辑已有测试）。
