<template>
  <aside
    ref="panel"
    class="browser-task-pane"
    :class="{ resizing }"
    :style="{ '--btp-width': visibleWidth + 'px' }"
    aria-label="Agent 浏览器"
  >
    <div ref="separator" class="btp-resize" role="separator" tabindex="0"
      aria-label="调整浏览器面板宽度" aria-orientation="vertical" title="拖动调整面板宽度"
      :aria-valuemin="minWidth" :aria-valuemax="availableWidth" :aria-valuenow="visibleWidth"
      @pointerdown="startResize" @pointermove="moveResize" @pointerup="releaseResize"
      @pointercancel="releaseResize" @lostpointercapture="releaseResize" @keydown="resizeWithKeyboard"
    ></div>
    <header class="btp-head">
      <span class="btp-title"><Globe :size="15" /> Agent 浏览器</span>
      <span
        v-if="session?.sandbox_id"
        class="btp-computer-badge"
        :title="`项目 Computer #${session.sandbox_id} · Generation ${session.sandbox_generation ?? '-'}`"
      >Computer #{{ session.sandbox_id }} · g{{ session.sandbox_generation ?? '-' }}</span>
      <div class="btp-head-actions">
        <button type="button" class="btp-refresh" title="刷新状态" aria-label="刷新状态"
          @click="refreshAll">↻</button>
      </div>
    </header>

    <template v-if="session">
      <nav class="btp-tabs" aria-label="Computer 工作台">
        <button
          v-for="tab in workbenchTabs" :key="tab.key" type="button"
          :class="{ active: workbenchTab === tab.key }"
          @click="selectWorkbenchTab(tab.key)"
        >{{ tab.label }}</button>
      </nav>

      <div v-if="workbenchTab === 'browser'" class="btp-tab-body">
        <BrowserSessionStatus :session="session" :error="error" :activity="activityText" />
        <BrowserToolbar
          :url="url" :title="title" :control-owner="session.control_owner"
          :interactive="interactive" :busy="busy"
          @back="sendNavigate('back')" @forward="sendNavigate('forward')"
          @reload="sendNavigate('reload')"
          @takeover="onTakeover" @release="onRelease" @close="onClose"
        />
        <BrowserTabs :tabs="session.tabs || []" @select="selectTab" />
        <div v-if="!runStreaming" class="btp-done">
          任务已结束，页面已保留；直接点击画面或点“接管浏览器”即可继续操作。
        </div>
        <div class="btp-viewport">
          <BrowserViewport
            v-if="wsUrl" :ws-url="wsUrl" :interactive="interactive"
            :control-owner="session.control_owner"
            @meta="onMeta" @error="onViewportError"
            @activity="onActivity" @tabs="onTabs"
            @control="onControl"
          />
          <div v-else class="btp-empty">正在获取浏览器画面…</div>
        </div>
        <BrowserActionTimeline :entries="timeline" :tools="tools || []" />
        <section v-if="downloads.length" class="btp-downloads">
          <div class="btp-dl-head">
            <span>下载文件</span>
            <button type="button" class="btp-link" @click="loadDownloads">刷新</button>
          </div>
          <ul class="btp-dl-list">
            <li v-for="item in downloads" :key="item.id">
              <button type="button" class="btp-link" @click="download(item)">
                {{ item.filename }}
              </button>
              <span class="btp-dl-meta">{{ formatSize(item.size) }}</span>
            </li>
          </ul>
        </section>
      </div>

      <div v-else-if="workbenchTab === 'computer'" class="btp-tab-body">
        <ComputerStatusPanel
          :visible="true" :workspace-id="computerWorkspaceId"
          @close="workbenchTab = 'browser'"
        />
      </div>

      <div v-else-if="workbenchTab === 'terminal'" class="btp-tab-body btp-frame-wrap">
        <iframe v-if="terminalUrl" :src="terminalUrl" class="btp-frame" title="Computer 终端"></iframe>
        <div v-else class="btp-empty">正在打开终端…</div>
      </div>

      <div v-else-if="workbenchTab === 'desktop'" class="btp-tab-body btp-frame-wrap">
        <iframe v-if="desktopUrl" :src="desktopUrl" class="btp-frame" title="Computer 桌面"></iframe>
        <div v-else class="btp-empty">正在打开桌面…</div>
      </div>

      <div v-else-if="workbenchTab === 'services'" class="btp-tab-body">
        <div class="btp-dl-head">
          <span>项目服务</span>
          <button type="button" class="btp-link" @click="loadServices">刷新</button>
        </div>
        <ul class="btp-service-list">
          <li v-for="svc in services" :key="svc.id">
            <div class="btp-service-name">
              <strong>{{ svc.name }}</strong>
              <span class="btp-muted">:{{ svc.port }}</span>
            </div>
            <div class="btp-service-actions">
              <span class="btp-dl-meta">{{ svc.observed_state }}</span>
              <button type="button" class="btp-link" @click="openServicePreview(svc)">打开预览</button>
            </div>
          </li>
        </ul>
        <p v-if="!services.length" class="btp-muted btp-pad">当前项目没有服务。</p>
      </div>

      <div v-else class="btp-tab-body btp-empty">
        <p>文件面板与当前 Computer 共享同一 <code>/workspace</code>。</p>
        <button type="button" @click="openFiles">打开文件面板</button>
      </div>
    </template>

    <template v-else>
      <BrowserSessionStatus :session="null" :error="error" :activity="activityText" />
      <div v-if="awaitingBrowser" class="btp-waiting">
        <div class="btp-waiting-title">
          <span class="btp-spinner"></span>
          {{ waitingText }}
        </div>
        <BrowserActionTimeline :entries="timeline" :tools="tools || []" />
        <p class="btp-tip">Agent 打开网站后，这里会实时显示页面画面与操作位置。</p>
      </div>
      <div v-else class="btp-empty btp-start">
        <Globe :size="22" :stroke-width="1.6" />
        <p>Agent 还没有打开浏览器。你可以直接打开一个网站，或让 Agent 在任务中自动打开。</p>
        <div class="btp-open">
          <input
            v-model="urlInput" type="url" placeholder="https://example.com"
            aria-label="要打开的网址" @keyup.enter="openUrl"
          />
          <button type="button" :disabled="busy || !urlInput.trim()" @click="openUrl">
            打开网站
          </button>
        </div>
        <p v-if="error" class="btp-error">{{ error }}</p>
        <p class="btp-tip">
          浏览器运行在平台服务端。登录、MFA 或 CAPTCHA 时直接点击画面即可接管，
          人工处理后点“交还 Agent”继续执行。
        </p>
      </div>
    </template>
  </aside>
</template>

<script setup lang="ts">
/**
 * Agent 浏览器工作区面板。
 *
 * - 与 Sandbox Preview 分离：数据来自 Browser Automation Session；
 * - 会话由 Backend 管理，面板卸载只断开画面；
 * - 用户接管 / 交还走控制租约 API，viewer 只读，operator 才能操作；
 * - Agent 操作步骤来自 Run 事件派生的 browser_* ToolBlock，和画面同步实时展示。
 */
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { Globe } from '@lucide/vue'

import { browserApi, type BrowserDownloadInfo } from '@/api/browser'
import { computerApi, computerGatewayUrl } from '@/api/computer'
import { sandboxApi, type WorkspaceServiceInfo } from '@/api/sandbox'
import type { ToolBlock } from '@/features/run/blocks'
import { useResizablePanel } from '@/features/preview/useResizablePanel'
import BrowserActionTimeline, { type BrowserTimelineEntry } from './BrowserActionTimeline.vue'
import BrowserSessionStatus from './BrowserSessionStatus.vue'
import BrowserTabs from './BrowserTabs.vue'
import BrowserToolbar from './BrowserToolbar.vue'
import BrowserViewport from './BrowserViewport.vue'
import ComputerStatusPanel from '@/features/preview/ComputerStatusPanel.vue'
import { useBrowserSession } from './browserState'

const props = defineProps<{
  conversationId: number | null
  runId: string | null
  /** 当前 Run 的 browser_* 工具步骤（实时） */
  tools?: ToolBlock[]
  /** 当前 Run 是否仍在执行 */
  runStreaming?: boolean
}>()

const emit = defineEmits<{ (e: 'open-files'): void }>()

type WorkbenchTab = 'browser' | 'computer' | 'terminal' | 'desktop' | 'services' | 'files'
const workbenchTabs: { key: WorkbenchTab; label: string }[] = [
  { key: 'browser', label: '浏览器' },
  { key: 'computer', label: '电脑' },
  { key: 'terminal', label: '终端' },
  { key: 'desktop', label: '桌面' },
  { key: 'services', label: '服务' },
  { key: 'files', label: '文件' },
]
const workbenchTab = ref<WorkbenchTab>('browser')
const terminalUrl = ref('')
const desktopUrl = ref('')
const services = ref<WorkspaceServiceInfo[]>([])

const {
  session, wsUrl, error, busy, refresh, open, takeover, release, close,
  startPolling, stopPolling, attachSessionById,
} = useBrowserSession(
  () => props.conversationId,
  () => props.runId,
  () => Boolean(props.runStreaming),
)

// 面板宽度与文件预览 / 文件面板共用记忆，切换面板时不闪回不同宽度。
const panel = ref<HTMLElement>()
const separator = ref<HTMLElement>()
const {
  visibleWidth, minWidth, availableWidth, resizing,
  startResize, moveResize, releaseResize, resizeWithKeyboard,
} = useResizablePanel(panel, separator, {
  width: 620, minWidth: 320, storageKey: 'workspace-side-panel-width',
})

const urlInput = ref('')
const url = ref('')
const title = ref('')
const downloads = ref<BrowserDownloadInfo[]>([])
const timeline = ref<BrowserTimelineEntry[]>([])
const computerWorkspaceId = computed(() => {
  const value = (session.value as any)?.workspace_id
  return typeof value === 'number' ? value : null
})

async function selectWorkbenchTab(tab: WorkbenchTab) {
  workbenchTab.value = tab
  if (tab === 'terminal') await loadTerminal()
  if (tab === 'desktop') await loadDesktop()
  if (tab === 'services') await loadServices()
}

async function loadTerminal() {
  const workspaceId = computerWorkspaceId.value
  if (!workspaceId) return
  try {
    const sessionInfo = await computerApi.terminal(workspaceId)
    const ticket = await computerApi.issueTicket(workspaceId, 'terminal')
    const separator = sessionInfo.terminal_path.includes('?') ? '&' : '?'
    terminalUrl.value = `${ticket.gateway_path}${sessionInfo.terminal_path}` +
      `${separator}ticket=${encodeURIComponent(ticket.ticket)}`
  } catch (exc: any) {
    error.value = exc?.response?.data?.message || exc?.message || '终端打开失败'
  }
}

async function loadDesktop() {
  const workspaceId = computerWorkspaceId.value
  if (!workspaceId) return
  try {
    const ticket = await computerApi.issueTicket(workspaceId, 'desktop')
    desktopUrl.value = computerGatewayUrl(ticket, 'vnc/index.html')
  } catch (exc: any) {
    error.value = exc?.response?.data?.message || exc?.message || '桌面打开失败'
  }
}

async function loadServices() {
  const workspaceId = computerWorkspaceId.value
  if (!workspaceId) return
  try {
    const result = await sandboxApi.listServices(workspaceId)
    services.value = result.items || []
  } catch (exc: any) {
    error.value = exc?.response?.data?.message || exc?.message || '服务列表加载失败'
  }
}

async function openServicePreview(service: WorkspaceServiceInfo) {
  const workspaceId = computerWorkspaceId.value
  if (!workspaceId) return
  try {
    const grant = await sandboxApi.createPreviewGrant(workspaceId, service.id)
    const target = grant.url || grant.fallback_url
    if (target) window.open(target, '_blank', 'noopener')
  } catch (exc: any) {
    error.value = exc?.response?.data?.message || exc?.message || '预览打开失败'
  }
}

function openFiles() {
  emit('open-files')
}

const interactive = computed(() => session.value?.control_owner === 'user')
const tools = computed<ToolBlock[]>(() => props.tools || [])
const awaitingBrowser = computed(() => Boolean(!session.value && props.runStreaming))

const runningTool = computed(() => {
  for (let i = tools.value.length - 1; i >= 0; i -= 1) {
    if (tools.value[i].state === 'running') return tools.value[i]
  }
  return undefined
})

const waitingText = computed(() => {
  const tool = runningTool.value
  if (tool) return `${toolVerb(tool)}…`
  return 'Agent 正在准备浏览器…'
})

const activityText = computed(() => {
  if (error.value) return ''
  if (session.value?.control_owner === 'user') return ''
  const tool = runningTool.value
  if (tool) return `${toolVerb(tool)}…`
  if (!session.value && awaitingBrowser.value) return 'Agent 正在准备浏览器…'
  return ''
})

const TOOL_VERBS: Record<string, [string, string]> = {
  browser_search: ['已搜索网页', '正在搜索网页'],
  browser_open: ['已打开网站', '正在打开网站'],
  browser_navigate: ['已跳转页面', '正在跳转页面'],
  browser_snapshot: ['已读取页面结构', '正在读取页面结构'],
  browser_screenshot: ['已截图', '正在截图'],
  browser_click: ['已点击元素', '正在点击元素'],
  browser_fill: ['已填写输入框', '正在填写输入框'],
  browser_press: ['已发送按键', '正在发送按键'],
  browser_select: ['已选择选项', '正在选择选项'],
  browser_scroll: ['已滚动页面', '正在滚动页面'],
  browser_wait: ['已等待页面', '正在等待页面'],
  browser_tabs: ['已读取标签页', '正在读取标签页'],
  browser_switch_tab: ['已切换标签页', '正在切换标签页'],
  browser_close_tab: ['已关闭标签页', '正在关闭标签页'],
  browser_batch: ['已批量操作', '正在批量操作'],
  browser_upload: ['已上传文件', '正在上传文件'],
  browser_download: ['已获取下载', '正在获取下载'],
  browser_confirm_action: ['已确认执行', '正在确认执行'],
}

function toolVerb(tool: ToolBlock): string {
  if (tool.state === 'failed') return '浏览器操作失败'
  const verbs = TOOL_VERBS[tool.name] || ['已完成', '正在执行']
  return tool.state === 'running' ? verbs[1] : verbs[0]
}

function nowText() {
  return new Date().toLocaleTimeString('zh-CN', { hour12: false })
}

function pushTimeline(kind: BrowserTimelineEntry['kind'], label: string) {
  timeline.value = [
    ...timeline.value,
    { time: nowText(), kind, label },
  ].slice(-50)
}

function onMeta(payload: { url: string; title: string }) {
  if (payload.url && payload.url !== url.value) {
    pushTimeline('nav', payload.url)
  }
  url.value = payload.url || url.value
  title.value = payload.title || title.value
}

function onActivity(payload: Record<string, any>) {
  if (payload.phase !== 'start') return
  const action = String(payload.action || '')
  if (action === 'navigate') return
  const label = String(payload.label || '').trim()
  const verb = action === 'click' ? '点击'
    : action === 'fill' ? '填写'
      : action === 'press' ? '按键'
        : action === 'select' ? '选择'
          : action === 'scroll' ? '滚动页面'
            : action === 'upload' ? '上传文件' : '操作'
  pushTimeline('action', label ? `${verb}「${label}」` : verb)
}

function onViewportError(message: string) {
  pushTimeline('error', message)
}

function onTabs(payload: { tabs: any[]; active_tab_id: string }) {
  if (!session.value) return
  session.value = {
    ...session.value,
    tabs: payload.tabs || session.value.tabs,
    active_tab_id: payload.active_tab_id || session.value.active_tab_id,
  }
}

function onControl(payload: Record<string, any>) {
  if (!session.value) return
  const previous = session.value.control_owner
  const owner = payload.control_owner === 'user' ? 'user' : 'none'
  const version = Number(payload.lease_version)
  if (owner === previous && !Number.isFinite(version)) return
  session.value = {
    ...session.value,
    control_owner: owner,
    control_lease_version: Number.isFinite(version)
      ? version
      : session.value.control_lease_version,
  }
  if (owner !== previous) {
    pushTimeline('control', owner === 'user' ? '已接管浏览器' : '控制权已释放')
  }
}

async function refreshAll() {
  await refresh()
  if (session.value) {
    url.value = session.value.current_url || url.value
    title.value = session.value.current_title || title.value
    await loadDownloads()
  }
}

let refreshTimer: number | undefined
function scheduleRefresh(delay = 200) {
  if (refreshTimer) clearTimeout(refreshTimer)
  refreshTimer = window.setTimeout(() => {
    refreshTimer = undefined
    void refresh()
  }, delay)
}

function sessionIdFromTools(): string {
  for (let i = tools.value.length - 1; i >= 0; i -= 1) {
    const tool = tools.value[i]
    if (tool.name !== 'browser_open' || !tool.output) continue
    const text = typeof tool.output === 'string' ? tool.output : JSON.stringify(tool.output)
    const matched = /"session_id"\s*:\s*"([A-Za-z0-9_-]+)"/.exec(text)
    if (matched) return matched[1]
  }
  return ''
}

const toolSignature = computed(() => tools.value
  .map((tool) => `${tool.key}:${tool.state}:${tool.durationMs || 0}:${tool.output ? 1 : 0}`)
  .join('|'))

watch(toolSignature, () => {
  scheduleRefresh(150)
  const sessionId = sessionIdFromTools()
  if (sessionId) void attachSessionById(sessionId)
  const latest = tools.value[tools.value.length - 1]
  if (latest?.name === 'browser_download' && latest.state === 'done') {
    window.setTimeout(() => void refreshAll(), 300)
  }
})

async function openUrl() {
  const target = urlInput.value.trim()
  if (!target) return
  try {
    const created = await open(target)
    url.value = created.current_url || target
    title.value = created.current_title || ''
    urlInput.value = ''
    pushTimeline('nav', url.value)
  } catch {
    // error 已在 composable 中记录
  }
}

async function onTakeover() {
  await takeover()
  pushTimeline('control', '用户接管浏览器')
}

async function onRelease() {
  await release()
  pushTimeline('control', '交还 Agent')
}

async function onClose() {
  await close()
  timeline.value = []
  downloads.value = []
}

function selectTab(tabId: string) {
  if (!session.value || !interactive.value) return
  void browserApi.activateTab(session.value.id, tabId).then(() => refresh())
}

function sendNavigate(action: 'back' | 'forward' | 'reload') {
  // SandboxBrowserView（BrowserViewport 内部）监听该事件执行历史导航
  window.dispatchEvent(new CustomEvent('gap-browser-navigate', { detail: action }))
}

async function loadDownloads() {
  if (!session.value) return
  try {
    const result = await browserApi.listDownloads(session.value.id)
    downloads.value = result.downloads || []
  } catch {
    downloads.value = []
  }
}

async function download(item: BrowserDownloadInfo) {
  if (!session.value || !item.id) return
  try {
    const blob = await browserApi.downloadFile(session.value.id, item.id)
    const link = document.createElement('a')
    link.href = URL.createObjectURL(blob)
    link.download = item.filename || 'download.bin'
    link.click()
    URL.revokeObjectURL(link.href)
    pushTimeline('download', item.filename || '下载文件')
  } catch (exc: any) {
    pushTimeline('error', exc?.message || '下载失败')
  }
}

function formatSize(size: number) {
  if (!size) return ''
  if (size < 1024) return `${size} B`
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`
  return `${(size / 1024 / 1024).toFixed(1)} MB`
}

watch(
  () => session.value?.id,
  (value) => {
    workbenchTab.value = 'browser'
    terminalUrl.value = ''
    desktopUrl.value = ''
    services.value = []
    if (value) {
      url.value = session.value?.current_url || ''
      title.value = session.value?.current_title || ''
      pushTimeline('meta', '浏览器会话已连接')
      void loadDownloads()
    }
  },
)

onMounted(() => {
  void refreshAll()
  const sessionId = sessionIdFromTools()
  if (sessionId) void attachSessionById(sessionId)
  startPolling()
})

onUnmounted(() => {
  stopPolling()
  if (refreshTimer) clearTimeout(refreshTimer)
})
</script>

<style scoped>
.browser-task-pane {
  position: relative;
  display: flex; flex-direction: column; min-width: 0; height: 100%;
  flex: none; width: var(--btp-width, 520px); max-width: 100%;
  border-left: 1px solid var(--ui-border, #e4e7ed);
  background: var(--ui-surface, #fff);
}
/* 左缘拖拽调宽 */
.btp-resize {
  position: absolute; left: 0; top: 0; bottom: 0; width: 12px; z-index: 5;
  cursor: col-resize; touch-action: none; outline-offset: -2px;
}
.btp-resize::after {
  content: ''; position: absolute; inset: 0 auto 0 0; width: 2px; background: transparent;
}
.btp-resize:hover::after, .btp-resize:focus-visible::after, .resizing .btp-resize::after {
  background: var(--ui-accent, #409eff);
}
.browser-task-pane.resizing :deep(iframe) { pointer-events: none; }
.btp-head {
  display: flex; align-items: center; justify-content: space-between;
  padding: 8px 10px; border-bottom: 1px solid var(--ui-border, #e4e7ed);
}
.btp-head-actions { display: inline-flex; align-items: center; gap: 4px; }
.btp-head-actions .btp-refresh { width: auto; padding: 0 6px; font-size: 12px; }
.btp-tabs {
  display: flex; gap: 2px; padding: 4px 8px; overflow-x: auto;
  border-bottom: 1px solid var(--ui-border, #e4e7ed);
}
.btp-tabs button {
  flex: none; border: 0; border-radius: 6px; padding: 4px 8px;
  background: transparent; color: var(--ui-text-secondary, #606266);
  font-size: 12px; cursor: pointer; white-space: nowrap;
}
.btp-tabs button:hover { background: var(--ui-hover, #f5f7fa); }
.btp-tabs button.active {
  background: var(--ui-accent-soft, #ecf5ff);
  color: var(--ui-accent, #409eff); font-weight: 600;
}
.btp-tab-body {
  flex: 1; min-height: 0; display: flex; flex-direction: column; overflow: auto;
}
.btp-frame-wrap { overflow: hidden; }
.btp-frame { flex: 1; width: 100%; min-height: 540px; border: 0; background: #fff; }
.btp-service-list { list-style: none; margin: 0; padding: 0; }
.btp-service-list li {
  display: flex; align-items: center; justify-content: space-between;
  gap: 8px; padding: 8px 10px; border-bottom: 1px solid var(--ui-border, #e4e7ed);
}
.btp-service-name { display: inline-flex; align-items: center; gap: 4px; min-width: 0; }
.btp-service-actions { display: inline-flex; align-items: center; gap: 6px; }
.btp-title {
  display: inline-flex; align-items: center; gap: 6px; font-size: 13px; font-weight: 600;
  color: var(--ui-text, #303133);
}
.btp-computer-badge {
  flex: 1; min-width: 0; margin: 0 8px; padding: 1px 8px;
  border-radius: 10px; background: var(--ui-fill-light, #f4f4f5);
  color: var(--ui-text-secondary, #606266); font-size: 11px;
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
}
.btp-refresh {
  width: 24px; height: 24px; border: none; background: transparent; cursor: pointer;
  color: var(--ui-text-secondary, #606266); font-size: 14px;
}
.btp-viewport { flex: 1; min-height: 0; background: #1f2430; }
.btp-done {
  padding: 5px 10px; font-size: 11.5px; line-height: 1.4;
  color: #8a6d1f; background: #fdf6e3; border-bottom: 1px solid #f3e6bf;
}
.btp-empty {
  flex: 1; display: flex; flex-direction: column; align-items: center;
  justify-content: center; gap: 10px; padding: 24px; text-align: center;
  color: var(--ui-text-secondary, #606266); font-size: 12.5px;
}
.btp-start p { margin: 0; line-height: 1.6; max-width: 320px; }
.btp-open { display: flex; gap: 6px; width: min(340px, 100%); }
.btp-open input {
  flex: 1; min-width: 0; padding: 6px 10px; border-radius: 6px;
  border: 1px solid var(--ui-border, #dcdfe6); font-size: 12.5px;
}
.btp-open button {
  padding: 6px 12px; border-radius: 6px; border: 1px solid var(--ui-accent, #409eff);
  background: var(--ui-accent, #409eff); color: #fff; font-size: 12.5px; cursor: pointer;
}
.btp-open button:disabled { opacity: .5; cursor: not-allowed; }
.btp-error { color: #c45656; }
.btp-tip { opacity: .75; font-size: 11.5px; }
.btp-waiting {
  flex: 1; min-height: 0; display: flex; flex-direction: column;
  padding: 16px 12px 10px; gap: 8px;
}
.btp-waiting-title {
  display: flex; align-items: center; gap: 8px; justify-content: center;
  font-size: 12.5px; color: var(--ui-text-secondary, #606266);
}
.btp-waiting .browser-timeline { flex: 1; border: 1px solid var(--ui-border, #e4e7ed); border-radius: 8px; }
.btp-waiting .btp-tip { text-align: center; margin: 0; }
.btp-spinner {
  width: 14px; height: 14px; border-radius: 50%;
  border: 2px solid rgba(64, 158, 255, .25); border-top-color: #409eff;
  animation: btp-spin .9s linear infinite;
}
@keyframes btp-spin { to { transform: rotate(360deg); } }
.btp-downloads {
  border-top: 1px solid var(--ui-border, #e4e7ed);
  max-height: 140px; overflow-y: auto; padding: 6px 10px 8px;
}
.btp-dl-head {
  display: flex; justify-content: space-between; align-items: center;
  font-size: 11.5px; font-weight: 600; color: var(--ui-text-secondary, #606266);
}
.btp-dl-list { list-style: none; margin: 4px 0 0; padding: 0; }
.btp-dl-list li { display: flex; gap: 8px; align-items: baseline; font-size: 12px; padding: 2px 0; }
.btp-dl-meta { opacity: .7; font-size: 11px; }
.btp-link {
  border: none; background: transparent; padding: 0; cursor: pointer;
  color: var(--ui-accent, #409eff); font-size: 12px; text-align: left;
}
.btp-dl-empty { font-size: 11.5px; opacity: .7; margin-top: 4px; }
@media (prefers-reduced-motion: reduce) { .btp-spinner { animation: none; } }
</style>
