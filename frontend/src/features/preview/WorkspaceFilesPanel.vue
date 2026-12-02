<template>
  <div class="wf-backdrop" :class="{ visible: maximized }" aria-hidden="true" @click="closeOverlay"></div>
  <aside
    ref="panel"
    class="workspace-files"
    aria-label="工作目录文件"
    :class="{ maximized, resizing }"
    :style="{ '--wf-width': visibleWidth + 'px' }"
  >
    <div v-if="!maximized" ref="separator" class="wf-resize" role="separator" tabindex="0"
      aria-label="调整面板宽度" aria-orientation="vertical" title="拖动调整面板宽度"
      :aria-valuemin="minWidth" :aria-valuemax="availableWidth" :aria-valuenow="visibleWidth"
      @pointerdown="startResize" @pointermove="moveResize" @pointerup="releaseResize"
      @pointercancel="releaseResize" @lostpointercapture="releaseResize" @keydown="resizeWithKeyboard"
    ></div>

    <!-- 头部：标题 + 文件数 + 刷新/打包下载/放大/关闭 -->
    <header class="wf-head">
      <FolderOpen :size="16" aria-hidden="true" />
      <strong>工作目录</strong>
      <span v-if="displayCount" class="wf-count">{{ displayCount }} 个文件</span>
      <div class="wf-actions">
        <button type="button" class="wf-icon-btn" title="刷新" aria-label="刷新文件列表" :disabled="loading" @click="$emit('refresh')">
          <LoaderCircle v-if="loading" class="mini-spin" :size="15" />
          <RefreshCw v-else :size="15" />
        </button>
        <button type="button" class="wf-icon-btn" title="打包下载（ZIP）" aria-label="打包下载全部文件"
          :disabled="downloading || !files.length" @click="$emit('download-zip')">
          <LoaderCircle v-if="downloading" class="mini-spin" :size="15" />
          <Download v-else :size="15" />
        </button>
        <button type="button" class="wf-icon-btn" :title="maximized ? '还原面板' : '放大面板'"
          :aria-label="maximized ? '还原面板' : '放大面板'" @click="maximized = !maximized">
          <component :is="maximized ? Minimize : Maximize" :size="15" />
        </button>
        <button type="button" class="wf-icon-btn" title="关闭（Esc）" aria-label="关闭文件面板" @click="closeOverlay">
          <X :size="15" />
        </button>
      </div>
    </header>

    <div ref="body" class="wf-body">
      <!-- 左：项目文件树（层级索引） -->
      <ul class="wf-tree" :style="{ '--wf-tree-width': treeWidth + 'px' }" aria-label="工作目录文件树">
        <li v-if="treeLoadingView && !rows.length" class="wf-state" role="status">
          <LoaderCircle class="mini-spin" :size="16" />
          <span>正在加载文件列表…</span>
        </li>
        <li v-else-if="treeErrorView" class="wf-state wf-error" role="alert">
          <CircleAlert :size="16" />
          <span>{{ treeErrorView }}</span>
          <button type="button" class="wf-link-btn" @click="retryTree">重试</button>
        </li>
        <li v-else-if="!rows.length" class="wf-state">
          <FolderOpen :size="16" />
          <span>工作目录暂无文件，任务产出的文件会显示在这里</span>
        </li>
        <template v-else>
          <li v-for="row in rows" :key="row.key">
            <button
              v-if="row.kind === 'dir'"
              type="button" class="wf-row wf-dir" :style="{ paddingInlineStart: 6 + row.depth * 14 + 'px' }"
              :aria-expanded="row.expanded" @click="toggleDir(row.path)"
            >
              <ChevronRight class="wf-chevron" :class="{ open: row.expanded }" :size="13" />
              <component :is="row.expanded ? FolderOpen : Folder" class="wf-folder" :size="15" />
              <span class="wf-name">{{ row.name }}</span>
              <LoaderCircle v-if="loadingDirs.has(row.path)" class="mini-spin wf-dir-loading" :size="12" />
            </button>
            <button
              v-else
              type="button" class="wf-row wf-file" :class="{ selected: preview?.path === row.path }"
              :style="{ paddingInlineStart: 6 + row.depth * 14 + 'px' }" :title="row.path"
              @click="openFile(row)"
            >
              <span class="wf-kind-icon" :style="{ color: rowMeta(row).color, background: rowMeta(row).bg }">
                <component :is="rowMeta(row).icon" :size="14" />
              </span>
              <span class="wf-name">{{ row.name }}</span>
              <span class="wf-size">{{ row.file ? formatSize(row.file.size) : '' }}</span>
            </button>
          </li>
        </template>
        <li v-if="!lazy && truncated" class="wf-truncated">文件较多，仅显示前 {{ files.length }} 个</li>
      </ul>

      <!-- 树 / 预览分隔线：拖动调整文件树宽度 -->
      <div ref="treeSeparator" class="wf-splitter" role="separator" tabindex="0"
        aria-label="调整文件树宽度" aria-orientation="vertical" title="拖动调整文件树宽度"
        @pointerdown="startTreeResize" @pointermove="moveTreeResize"
        @pointerup="endTreeResize" @pointercancel="endTreeResize"
        @lostpointercapture="endTreeResize" @dblclick="resetTreeWidth"
        @keydown="treeResizeWithKeyboard"
      ></div>

      <!-- 右：文件内容（多文件页签；点文件名原位预览，树保持可见） -->
      <section class="wf-content" aria-label="文件内容">
        <PreviewTabStrip
          v-if="tabs && tabs.length"
          :tabs="tabs || []" :active-path="preview?.path || ''"
          @select="$emit('select-tab', $event)" @close="$emit('close-tab', $event)"
          @action="onTabAction"
        />
        <div class="wf-content-head">
          <template v-if="preview">
            <el-tooltip :content="preview.path" placement="bottom" :show-after="300">
              <span class="wf-content-name" :title="preview.path">{{ preview.name }}</span>
            </el-tooltip>
            <span v-if="preview.data?.size != null" class="wf-size">{{ formatSize(preview.data.size) }}</span>
            <button type="button" class="wf-icon-btn" title="下载" aria-label="下载当前文件" @click="$emit('download')">
              <Download :size="15" />
            </button>
            <button type="button" class="wf-icon-btn" title="关闭预览" aria-label="关闭文件预览" @click="$emit('close-preview')">
              <X :size="15" />
            </button>
          </template>
          <span v-else class="wf-content-name">文件内容</span>
        </div>
        <FilePreviewBody
          v-if="preview"
          :data="preview.data" :loading="preview.loading" :error="preview.error"
          @open-original="emit('open-original', $event)"
        />
        <div v-else class="wf-state wf-hint">
          <FileSearch :size="17" />
          <span>点击左侧文件名，在此预览文件内容</span>
        </div>
      </section>
    </div>
  </aside>
</template>

<script setup lang="ts">
/**
 * 工作目录文件面板（VS Code 资源管理器式）：
 * 左侧项目文件树作层级索引（目录在前、可展开折叠），点文件名 → 右侧原位预览内容；
 * 支持手动刷新、打包下载（ZIP）、拖动调宽与放大。
 */
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import {
  ChevronRight, CircleAlert, Download, FileSearch, Folder, FolderOpen,
  LoaderCircle, Maximize, Minimize, RefreshCw, X,
} from '@lucide/vue'
import {
  conversationApi, type PreviewContent, type WorkspaceFile,
} from '@/api/conversations'
import FilePreviewBody from './FilePreviewBody.vue'
import PreviewTabStrip, { type PreviewTabItem } from './PreviewTabStrip.vue'
import { fileKindMeta } from './fileKinds'
import {
  buildFileTree, flattenFileTree, type FileTreeNode, type FileTreeRowView,
} from './fileTree'
import { useResizablePanel } from './useResizablePanel'

const props = defineProps<{
  files: WorkspaceFile[]
  /** 当前会话（提供后文件树按目录懒加载，完整浏览不截断） */
  conversationId?: number | null
  loading?: boolean
  error?: string
  truncated?: boolean
  /** 打包下载进行中 */
  downloading?: boolean
  /** 当前预览（右侧内容区；null 时显示提示） */
  preview?: {
    name: string
    path: string
    loading: boolean
    error: string
    data: PreviewContent | null
  } | null
  /** 已打开的文件页签（点击多个文件逐页签打开） */
  tabs?: PreviewTabItem[]
}>()

const emit = defineEmits<{
  open: [path: string, name: string]
  refresh: []
  close: []
  'download-zip': []
  download: []
  'open-original': [path: string]
  'close-preview': []
  'select-tab': [path: string]
  'close-tab': [path: string]
  'tab-action': [action: string, path: string]
}>()

function onTabAction(action: string, path: string) {
  emit('tab-action', action, path)
}

// ── 文件树 ────────────────────────────────────────────────────────────────
// 会话可用时按目录懒加载（任意数量文件均可展开查看）；旧数据回退到扁平清单。
const lazy = computed(() => props.conversationId != null)
const collapsed = reactive(new Set<string>())
const expanded = reactive(new Set<string>())
const loadingDirs = reactive(new Set<string>())
const childrenMap = reactive<Record<string, FileTreeNode[]>>({})
const treeLoading = ref(false)
const treeError = ref('')

const treeLoadingView = computed(() => (lazy.value ? treeLoading.value : !!props.loading))
const treeErrorView = computed(() => (lazy.value ? treeError.value : props.error || ''))
const loadedFileCount = computed(() => Object.values(childrenMap)
  .reduce((total, nodes) => total + nodes.filter((node) => !node.dir).length, 0))
const displayCount = computed(() => (lazy.value ? loadedFileCount.value : props.files.length))

const rows = computed<FileTreeRowView[]>(() => {
  if (!lazy.value) {
    return flattenFileTree(
      buildFileTree(props.files), (path) => !collapsed.has(path),
    ).map(({ node, depth }) => ({
      key: node.path,
      name: node.name,
      path: node.path,
      depth,
      kind: node.dir ? 'dir' : 'file',
      expanded: node.dir && !collapsed.has(node.path),
      file: node.file,
    }))
  }
  const visible: FileTreeRowView[] = []
  const walk = (nodes: FileTreeNode[], depth: number) => {
    for (const node of nodes) {
      const isExpanded = node.dir && expanded.has(node.path)
      visible.push({
        key: node.path,
        name: node.name,
        path: node.path,
        depth,
        kind: node.dir ? 'dir' : 'file',
        expanded: isExpanded,
        file: node.file,
      })
      if (isExpanded) walk(childrenMap[node.path] || [], depth + 1)
    }
  }
  walk(childrenMap[''] || [], 0)
  return visible
})

async function loadDir(path: string) {
  const conversationId = props.conversationId
  if (!conversationId || loadingDirs.has(path)) return
  loadingDirs.add(path)
  if (!path) treeLoading.value = true
  treeError.value = ''
  try {
    const response = await conversationApi.fileTree(conversationId, path)
    childrenMap[path] = (response.entries || []).map((entry): FileTreeNode => ({
      path: entry.path,
      name: entry.name,
      dir: entry.is_dir,
      file: entry.is_dir ? undefined : {
        path: entry.path,
        name: entry.name,
        size: entry.size,
        mtime: entry.mtime,
        kind: entry.kind || '',
      },
      children: [],
    }))
  } catch {
    if (!path) treeError.value = '无法加载文件列表'
    else if (childrenMap[path] == null) childrenMap[path] = []
  } finally {
    loadingDirs.delete(path)
    if (!path) treeLoading.value = false
  }
}

function resetLazyTree() {
  for (const key of Object.keys(childrenMap)) delete childrenMap[key]
  expanded.clear()
  loadingDirs.clear()
  treeError.value = ''
}

async function reloadLoadedDirs() {
  if (!lazy.value) return
  const dirs = ['', ...Array.from(expanded)]
  await Promise.all(dirs.map((path) => loadDir(path)))
}

async function toggleDir(path: string) {
  if (!lazy.value) {
    if (collapsed.has(path)) collapsed.delete(path)
    else collapsed.add(path)
    return
  }
  if (expanded.has(path)) {
    expanded.delete(path)
    return
  }
  if (!childrenMap[path]) await loadDir(path)
  expanded.add(path)
}

function retryTree() {
  if (lazy.value) void reloadLoadedDirs()
  else emit('refresh')
}

onMounted(() => {
  if (lazy.value) void loadDir('')
})

watch(() => props.conversationId, (current, previous) => {
  if (current === previous) return
  resetLazyTree()
  if (current != null) void loadDir('')
})

// Agent 写入文件后父组件刷新清单：同步刷新根目录与所有已展开目录
watch(() => props.files, () => {
  if (lazy.value) void reloadLoadedDirs()
})

function openFile(row: FileTreeRowView) {
  if (row.file) emit('open', row.file.path, row.file.name)
}

/** 文件行的类型图标 / 配色 */
function rowMeta(row: FileTreeRowView) {
  return fileKindMeta(row.file?.kind || '')
}

function formatSize(size: number): string {
  if (size < 1024) return `${size} B`
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`
  return `${(size / 1024 / 1024).toFixed(1)} MB`
}

// ── 文件树 / 预览分隔线拖动 ─────────────────────────────────────────────────
const TREE_WIDTH_KEY = 'workspace-tree-width'
const body = ref<HTMLElement>()
const treeSeparator = ref<HTMLElement>()
const treeWidth = ref(readTreeWidth())
let treeDrag: { pointerId: number; startX: number; startWidth: number } | undefined

function readTreeWidth(): number {
  try {
    const value = Number(localStorage.getItem(TREE_WIDTH_KEY))
    return Number.isFinite(value) && value >= 160 ? value : 236
  } catch {
    return 236
  }
}

function persistTreeWidth() {
  try { localStorage.setItem(TREE_WIDTH_KEY, String(Math.round(treeWidth.value))) } catch { /* 忽略写入失败 */ }
}

function maxTreeWidth(): number {
  return Math.max(220, (body.value?.clientWidth || 800) - 220)
}

function startTreeResize(event: PointerEvent) {
  if (!event.isPrimary || event.button !== 0 || !body.value) return
  event.preventDefault()
  ;(event.currentTarget as HTMLElement).setPointerCapture(event.pointerId)
  treeDrag = { pointerId: event.pointerId, startX: event.clientX, startWidth: treeWidth.value }
  document.body.style.cursor = 'col-resize'
  document.body.style.userSelect = 'none'
}

function moveTreeResize(event: PointerEvent) {
  if (!treeDrag || event.pointerId !== treeDrag.pointerId) return
  treeWidth.value = Math.min(
    maxTreeWidth(),
    Math.max(160, treeDrag.startWidth + event.clientX - treeDrag.startX),
  )
}

function endTreeResize(event: PointerEvent) {
  if (!treeDrag || event.pointerId !== treeDrag.pointerId) return
  treeDrag = undefined
  document.body.style.cursor = ''
  document.body.style.userSelect = ''
  persistTreeWidth()
}

function resetTreeWidth() {
  treeWidth.value = 236
  persistTreeWidth()
}

function treeResizeWithKeyboard(event: KeyboardEvent) {
  const step = event.shiftKey ? 48 : 16
  const sizes: Record<string, number> = {
    ArrowLeft: treeWidth.value - step, ArrowRight: treeWidth.value + step,
    Home: 160, End: maxTreeWidth(),
  }
  const size = sizes[event.key]
  if (typeof size !== 'number') return
  event.preventDefault()
  treeWidth.value = Math.min(maxTreeWidth(), Math.max(160, size))
  persistTreeWidth()
}

let bodyObserver: ResizeObserver | undefined
onMounted(() => {
  if (!body.value) return
  bodyObserver = new ResizeObserver(() => {
    const max = maxTreeWidth()
    if (treeWidth.value > max) treeWidth.value = max
  })
  bodyObserver.observe(body.value)
})

onBeforeUnmount(() => {
  treeDrag = undefined
  bodyObserver?.disconnect()
  document.body.style.cursor = ''
  document.body.style.userSelect = ''
})

// ── 面板宽度拖动 / 放大（与浏览器、文件预览共用同一宽度记忆）────────────────
const panel = ref<HTMLElement>()
const separator = ref<HTMLElement>()
const {
  visibleWidth, minWidth, availableWidth, maximized, resizing,
  startResize, moveResize, releaseResize, resizeWithKeyboard,
} = useResizablePanel(panel, separator, {
  width: 620, minWidth: 320, storageKey: 'workspace-side-panel-width',
})

function closeOverlay() {
  if (maximized.value) maximized.value = false
  else emit('close')
}
</script>

<style scoped>
.workspace-files {
  position: relative;
  flex: none;
  width: var(--wf-width);
  min-width: min(360px, 100%);
  max-width: 100%;
  border-left: 1px solid var(--ui-border);
  background: var(--ui-surface);
  display: flex;
  flex-direction: column;
  overflow: hidden;
}
/* 左缘拖拽调宽 */
.wf-resize {
  position: absolute; left: 0; top: 0; bottom: 0; width: 12px; z-index: 5;
  cursor: col-resize; touch-action: none; outline-offset: -2px;
}
.wf-resize::after {
  content: ''; position: absolute; inset: 0 auto 0 0; width: 2px; background: transparent;
}
.wf-resize:hover::after, .wf-resize:focus-visible::after, .resizing .wf-resize::after { background: var(--ui-accent); }
.workspace-files.resizing :deep(iframe) { pointer-events: none; }

/* 放大（最大化）：覆盖式大面板 */
.workspace-files.maximized {
  position: fixed; inset: 28px; z-index: var(--ui-z-dialog);
  width: auto; min-width: 0; max-width: none; height: auto;
  border: none; border-radius: var(--ui-radius-lg);
  box-shadow: var(--ui-shadow-md);
}
.wf-backdrop {
  display: none; position: fixed; inset: 0; z-index: calc(var(--ui-z-dialog) - 1); background: var(--ui-overlay);
}
.wf-backdrop.visible { display: block; }

/* 头部 */
.wf-head {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 10px 12px;
  border-bottom: 1px solid var(--ui-border);
  flex-shrink: 0;
  font-size: 13px;
  color: var(--ui-text);
}
.wf-head > svg { flex: none; color: var(--ui-accent); }
.wf-count { color: var(--ui-muted); font-size: 11px; }
.wf-actions { display: flex; align-items: center; gap: 2px; margin-inline-start: auto; }
.wf-icon-btn {
  width: 28px; height: 28px; padding: 0; border: none; border-radius: var(--ui-radius-sm);
  background: transparent; color: var(--ui-secondary); cursor: pointer;
  display: inline-flex; align-items: center; justify-content: center;
}
.wf-icon-btn:hover:not(:disabled) { background: var(--ui-hover); color: var(--ui-accent); }
.wf-icon-btn:disabled { opacity: .5; cursor: default; }

/* 主体：左树右内容 */
.wf-body { flex: 1; min-height: 0; display: flex; }
.wf-tree {
  flex: 0 0 var(--wf-tree-width, 236px); min-width: 0; margin: 0; padding: 4px; list-style: none;
  overflow: auto;
}
.wf-splitter {
  position: relative; flex: none; width: 9px; margin-inline: -4px;
  cursor: col-resize; touch-action: none; outline-offset: -2px; z-index: 2;
}
.wf-splitter::before {
  content: ''; position: absolute; inset: 0 auto 0 4px; width: 1px;
  background: var(--ui-border);
}
.wf-splitter:hover::before, .wf-splitter:focus-visible::before { background: var(--ui-accent); }
.wf-row {
  width: 100%; display: flex; align-items: center; gap: 5px; padding: 3px 6px;
  border: 0; border-radius: var(--ui-radius-sm); background: transparent; cursor: pointer;
  text-align: start; color: var(--ui-text); min-height: 24px;
}
.wf-row:hover { background: var(--ui-hover); }
.wf-row .wf-name {
  flex: 1; min-width: 0; font-size: 12.5px;
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
.wf-chevron {
  flex: none; color: var(--ui-muted); transition: transform var(--ui-duration) var(--ui-ease);
}
.wf-chevron.open { transform: rotate(90deg); }
.wf-folder { flex: none; color: var(--ui-warning); }
.wf-dir-loading { flex: none; margin-inline-start: auto; color: var(--ui-muted); }
.wf-dir .wf-name { font-weight: 550; }
.wf-kind-icon {
  width: 22px; height: 22px; flex: none; display: inline-flex; align-items: center; justify-content: center;
  border-radius: var(--ui-radius-sm);
}
.wf-file.selected { background: var(--ui-accent-soft); }
.wf-file.selected .wf-name { color: var(--ui-accent); font-weight: 550; }
.wf-size { flex: none; font-size: 11px; color: var(--ui-muted); font-variant-numeric: tabular-nums; }
.wf-truncated {
  padding: 8px 10px; font-size: 11px; color: var(--ui-warning);
  background: var(--ui-warning-soft); border-top: 1px solid var(--ui-hover);
}
.wf-state {
  display: flex; align-items: center; gap: 8px; justify-content: center; flex-wrap: wrap;
  padding: 32px 12px; color: var(--ui-secondary); font-size: 12.5px; text-align: center;
}
.wf-error { color: var(--ui-danger); }
.wf-link-btn {
  border: none; background: transparent; color: var(--ui-accent); cursor: pointer;
  font-size: 12px; padding: 2px 6px; border-radius: var(--ui-radius-sm);
}
.wf-link-btn:hover { background: var(--ui-accent-soft); }

/* 右侧内容区 */
.wf-content { flex: 1; min-width: 0; display: flex; flex-direction: column; }
.wf-content-head {
  display: flex; align-items: center; gap: 8px; flex: none;
  padding: 7px 10px; border-bottom: 1px solid var(--ui-border);
}
.wf-content-name {
  flex: 1; min-width: 0; font-size: 12.5px; font-weight: 600; color: var(--ui-text);
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
.wf-hint { flex: 1; justify-content: center; font-weight: 400; }

.mini-spin { flex: none; animation: wf-spin 1s linear infinite; }
@keyframes wf-spin { to { transform: rotate(360deg); } }
@media (prefers-reduced-motion: reduce) { .mini-spin { animation: none; } }

@media (max-width: 849px) {
  .workspace-files, .workspace-files.maximized {
    position: fixed; inset: var(--ui-header-height) 0 0 auto; z-index: var(--ui-z-dialog);
    width: 100vw; max-width: 100vw; min-width: 0; height: auto;
    border-left: 1px solid var(--ui-border); border-radius: 0; box-shadow: var(--ui-shadow-md);
  }
  .wf-backdrop { display: block; }
  .wf-resize, .wf-splitter, .wf-actions .wf-icon-btn:nth-of-type(3) { display: none; }
  .wf-body { flex-direction: column; }
  .wf-tree { flex: 0 0 45%; border-bottom: 1px solid var(--ui-border); }
}
</style>
