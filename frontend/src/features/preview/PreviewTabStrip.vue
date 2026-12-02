<template>
  <div class="preview-tabs" role="tablist" aria-label="已打开的文件">
    <div ref="scrollRef" class="preview-tabs-scroll">
      <el-tooltip v-for="tab in tabs" :key="tab.path" :content="tab.path" placement="bottom" :show-after="300">
        <div
          class="preview-tab"
          :class="{ active: tab.path === activePath, failed: Boolean(tab.error) }"
          role="tab" :aria-selected="tab.path === activePath" :title="tab.path"
          @click="emit('select', tab.path)"
          @auxclick="onAuxClick($event, tab.path)"
          @contextmenu.prevent="openMenu($event, tab.path)"
        >
          <LoaderCircle v-if="tab.loading" class="pt-spin" :size="13" />
          <component v-else :is="tabMeta(tab).icon" :size="13" :style="{ color: tabMeta(tab).color }" />
          <span class="pt-name">{{ tab.name }}</span>
          <button type="button" class="pt-close" :aria-label="`关闭 ${tab.name}`" @click.stop="emit('close', tab.path)">
            <X :size="12" />
          </button>
        </div>
      </el-tooltip>
    </div>
  </div>

  <Teleport to="body">
    <div v-if="menu" class="pt-menu-mask" @click="closeMenu" @contextmenu.prevent="closeMenu"></div>
    <div v-if="menu" class="pt-menu" :style="menuStyle" role="menu" aria-label="页签操作">
      <template v-for="item in menuItems" :key="item.key">
        <div v-if="item.separator" class="pt-menu-sep" role="separator"></div>
        <button v-else type="button" class="pt-menu-item" role="menuitem" :disabled="item.disabled"
          @click="choose(item.key)">
          {{ item.label }}
        </button>
      </template>
    </div>
  </Teleport>
</template>

<script setup lang="ts">
/**
 * 文件预览页签条：多文件并行打开、点击切换、右键常用操作（重新加载 / 下载 /
 * 复制路径 / 关闭 / 关闭其他 / 关闭右侧 / 全部关闭）。
 * 文件名过长时悬停气泡显示完整路径。
 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { LoaderCircle, X } from '@lucide/vue'
import type { PreviewContent } from '@/api/conversations'
import { fileKindMeta, KIND_META, type FileKindMeta } from './fileKinds'

export interface PreviewTabItem {
  name: string
  path: string
  loading: boolean
  error: string
  data: PreviewContent | null
}

const props = defineProps<{
  tabs: PreviewTabItem[]
  activePath: string
}>()

const emit = defineEmits<{
  select: [path: string]
  close: [path: string]
  action: [action: string, path: string]
}>()

function tabMeta(tab: PreviewTabItem): FileKindMeta {
  if (tab.data?.kind === 'pdf' && /\.docx$/i.test(tab.name)) {
    return { ...KIND_META.office, label: 'Word 版式' }
  }
  return fileKindMeta(tab.data?.kind || '')
}

function onAuxClick(event: MouseEvent, path: string) {
  if (event.button === 1) {
    event.preventDefault()
    emit('close', path)
  }
}

// 激活页签滚动到可见范围（页签条可横向滚动）
const scrollRef = ref<HTMLElement>()
watch(
  [() => props.activePath, () => props.tabs.length],
  async () => {
    await nextTick()
    scrollRef.value?.querySelector('.preview-tab.active')?.scrollIntoView({
      block: 'nearest', inline: 'nearest',
    })
  },
)

// ── 右键菜单 ────────────────────────────────────────────────────────────────
const MENU_WIDTH = 184
const MENU_HEIGHT = 252
const menu = ref<{ x: number; y: number; path: string } | null>(null)

const menuStyle = computed(() => menu.value
  ? { left: `${menu.value.x}px`, top: `${menu.value.y}px`, width: `${MENU_WIDTH}px` }
  : undefined)

const menuItems = computed(() => {
  const index = menu.value
    ? props.tabs.findIndex((tab) => tab.path === menu.value?.path)
    : -1
  return [
    { key: 'reload', label: '重新加载', separator: false, disabled: false },
    { key: 'download', label: '下载', separator: false, disabled: false },
    { key: 'copy-path', label: '复制文件路径', separator: false, disabled: false },
    { key: 'sep-1', label: '', separator: true, disabled: false },
    { key: 'close', label: '关闭', separator: false, disabled: false },
    { key: 'close-others', label: '关闭其他', separator: false, disabled: props.tabs.length <= 1 },
    { key: 'close-right', label: '关闭右侧', separator: false, disabled: index < 0 || index >= props.tabs.length - 1 },
    { key: 'close-all', label: '全部关闭', separator: false, disabled: false },
  ]
})

function openMenu(event: MouseEvent, path: string) {
  emit('select', path)
  const x = Math.max(8, Math.min(event.clientX, window.innerWidth - MENU_WIDTH - 8))
  const y = Math.max(8, Math.min(event.clientY, window.innerHeight - MENU_HEIGHT - 8))
  menu.value = { x, y, path }
}

function closeMenu() {
  menu.value = null
}

function choose(key: string) {
  if (!menu.value) return
  const path = menu.value.path
  closeMenu()
  emit('action', key, path)
}

function onGlobalKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape') closeMenu()
}

onMounted(() => {
  window.addEventListener('keydown', onGlobalKeydown)
  window.addEventListener('resize', closeMenu)
  window.addEventListener('scroll', closeMenu, true)
})
onBeforeUnmount(() => {
  window.removeEventListener('keydown', onGlobalKeydown)
  window.removeEventListener('resize', closeMenu)
  window.removeEventListener('scroll', closeMenu, true)
})
</script>

<style scoped>
.preview-tabs {
  flex: none;
  min-width: 0;
  border-bottom: 1px solid var(--ui-border);
  background: var(--ui-bg);
}
.preview-tabs-scroll {
  display: flex;
  align-items: stretch;
  gap: 2px;
  padding: 4px 6px 0;
  overflow-x: auto;
  scrollbar-width: thin;
}
.preview-tab {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  flex: 0 0 auto;
  max-width: 168px;
  min-width: 84px;
  height: 30px;
  padding: 0 5px 0 8px;
  border: 1px solid transparent;
  border-bottom: 0;
  border-radius: var(--ui-radius-sm) var(--ui-radius-sm) 0 0;
  color: var(--ui-secondary);
  font-size: 12px;
  cursor: pointer;
  user-select: none;
}
.preview-tab:hover { background: var(--ui-hover); color: var(--ui-text); }
.preview-tab.active {
  color: var(--ui-text);
  background: var(--ui-surface);
  border-color: var(--ui-border);
  box-shadow: inset 0 2px 0 var(--ui-accent);
}
.preview-tab.failed .pt-name { color: var(--ui-danger); }
.preview-tab svg { flex: none; }
.pt-name {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.pt-close {
  flex: none;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 18px;
  height: 18px;
  padding: 0;
  border: 0;
  border-radius: var(--ui-radius-sm);
  background: transparent;
  color: var(--ui-muted);
  cursor: pointer;
}
.pt-close:hover { color: var(--ui-danger); background: var(--ui-danger-soft); }
.pt-spin { animation: pt-spin 1s linear infinite; }
@keyframes pt-spin { to { transform: rotate(360deg); } }
@media (prefers-reduced-motion: reduce) { .pt-spin { animation: none; } }
</style>

<style>
.pt-menu-mask { position: fixed; inset: 0; z-index: calc(var(--ui-z-popover) - 1); }
.pt-menu {
  position: fixed;
  z-index: var(--ui-z-popover);
  padding: 4px;
  background: var(--ui-surface);
  border: 1px solid var(--ui-border);
  border-radius: var(--ui-radius-md);
  box-shadow: var(--ui-shadow-md);
}
.pt-menu-item {
  display: block;
  width: 100%;
  padding: 6px 10px;
  border: 0;
  border-radius: var(--ui-radius-sm);
  background: transparent;
  color: var(--ui-text);
  font-size: 12.5px;
  text-align: start;
  cursor: pointer;
}
.pt-menu-item:hover:not(:disabled) { background: var(--ui-hover); color: var(--ui-accent); }
.pt-menu-item:disabled { color: var(--ui-muted); cursor: default; opacity: .55; }
.pt-menu-sep { height: 1px; margin: 4px 6px; background: var(--ui-border); }
</style>
