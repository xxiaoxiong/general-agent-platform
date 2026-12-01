<template>
  <div class="browser-timeline" aria-label="浏览器操作时间线">
    <section class="bl-section">
      <div class="bl-head">
        <span>Agent 操作</span>
        <span v-if="tools?.length" class="bl-count">{{ tools.length }}</span>
      </div>
      <ol v-if="tools?.length" class="bl-list bl-tools">
        <li v-for="(tool, index) in tools.slice(-20)" :key="tool.key || index" class="bl-item">
          <span class="bl-time">{{ timeOf(tool) }}</span>
          <span class="bl-state" :class="tool.state">
            <LoaderCircle v-if="tool.state === 'running'" class="bl-spin" :size="12" />
            <CircleCheck v-else-if="tool.state === 'done'" :size="12" />
            <CircleX v-else :size="12" />
          </span>
          <span class="bl-text" :title="toolLabel(tool)">{{ toolLabel(tool) }}</span>
          <span v-if="tool.target" class="bl-target" :title="tool.target">{{ tool.target }}</span>
          <span v-if="tool.durationMs" class="bl-duration">{{ (tool.durationMs / 1000).toFixed(1) }}s</span>
        </li>
      </ol>
      <div v-else class="bl-empty">Agent 还没有执行浏览器操作</div>
    </section>

    <section class="bl-section">
      <div class="bl-head"><span>页面事件</span></div>
      <ol v-if="entries.length" class="bl-list">
        <li v-for="(item, index) in entries.slice(-30)" :key="index" class="bl-item">
          <span class="bl-time">{{ item.time }}</span>
          <span class="bl-kind" :class="`is-${item.kind}`">{{ kindLabel(item.kind) }}</span>
          <span class="bl-text" :title="item.label">{{ item.label }}</span>
        </li>
      </ol>
      <div v-else class="bl-empty">暂无页面跳转或控制权变化</div>
    </section>
  </div>
</template>

<script setup lang="ts">
/**
 * 浏览器操作时间线：实时展示 browser_* 工具步骤与页面事件。
 *
 * 工具步骤来自 Run 事件流（tool.started / tool.completed），
 * 页面事件来自 Browser Service WebSocket（meta / action / 控制权切换）。
 */
import { CircleCheck, CircleX, LoaderCircle } from '@lucide/vue'

import type { ToolBlock } from '@/features/run/blocks'

export interface BrowserTimelineEntry {
  time: string
  kind: 'nav' | 'meta' | 'control' | 'download' | 'error' | 'action'
  label: string
}

defineProps<{ entries: BrowserTimelineEntry[]; tools?: ToolBlock[] }>()

const TOOL_LABELS: Record<string, [string, string]> = {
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

const KIND_LABELS: Record<BrowserTimelineEntry['kind'], string> = {
  nav: '跳转', meta: '页面', control: '控制权', download: '下载', error: '错误', action: '操作',
}

function kindLabel(kind: BrowserTimelineEntry['kind']): string {
  return KIND_LABELS[kind] || kind
}

function toolLabel(tool: ToolBlock): string {
  if (tool.state === 'failed') return '浏览器操作失败'
  const verbs = TOOL_LABELS[tool.name] || ['已完成', '正在执行']
  return tool.state === 'running' ? verbs[1] : verbs[0]
}

function timeOf(tool: ToolBlock): string {
  if (!tool.startedAt) return ''
  return new Date(tool.startedAt).toLocaleTimeString('zh-CN', { hour12: false })
}
</script>

<style scoped>
.browser-timeline {
  border-top: 1px solid var(--ui-border, #e4e7ed);
  background: var(--ui-surface, #fff);
  max-height: 220px; overflow-y: auto; display: flex; flex-direction: column; min-height: 0;
}
.bl-section + .bl-section { border-top: 1px dashed var(--ui-border, #e4e7ed); }
.bl-head {
  display: flex; align-items: center; gap: 6px; padding: 6px 10px 2px;
  font-size: 11.5px; font-weight: 600; color: var(--ui-text-secondary, #606266);
  position: sticky; top: 0; background: inherit; z-index: 1;
}
.bl-count {
  padding: 0 5px; border-radius: 999px; font-size: 10.5px; font-weight: 500;
  background: var(--ui-fill, #f5f7fa); color: var(--ui-text-secondary, #606266);
}
.bl-list { list-style: none; margin: 0; padding: 0 10px 8px; }
.bl-item {
  display: flex; gap: 7px; align-items: baseline; padding: 2px 0;
  font-size: 11.5px; color: var(--ui-text-secondary, #606266);
}
.bl-time { flex: 0 0 52px; font-variant-numeric: tabular-nums; opacity: .7; }
.bl-kind {
  flex: 0 0 auto; padding: 0 5px; border-radius: 4px; font-size: 10.5px;
  background: var(--ui-fill, #f5f7fa);
}
.bl-kind.is-nav { color: #337ecc; }
.bl-kind.is-error { color: #c45656; }
.bl-kind.is-control { color: #b88230; }
.bl-kind.is-action { color: #409eff; }
.bl-state { flex: 0 0 auto; display: inline-flex; }
.bl-state.running { color: #409eff; }
.bl-state.done { color: #67c23a; }
.bl-state.failed { color: #f56c6c; }
.bl-spin { animation: bl-spin 1s linear infinite; }
@keyframes bl-spin { to { transform: rotate(360deg); } }
@media (prefers-reduced-motion: reduce) { .bl-spin { animation: none; } }
.bl-text { flex: 1 1 auto; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.bl-target {
  flex: 0 1 42%; min-width: 0; overflow: hidden; text-overflow: ellipsis;
  white-space: nowrap; opacity: .72; font-family: var(--ui-font-mono, monospace);
}
.bl-duration { flex: 0 0 auto; opacity: .65; font-variant-numeric: tabular-nums; }
.bl-empty { padding: 0 10px 8px; font-size: 11.5px; opacity: .7; }
</style>
