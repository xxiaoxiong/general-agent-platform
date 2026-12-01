<template>
  <div ref="stage" class="browser-viewport">
    <SandboxBrowserView
      :ws-url="wsUrl"
      @meta="(payload) => emit('meta', payload)"
      @error="(message) => emit('error', message)"
      @activity="onActivity"
      @tabs="(payload) => emit('tabs', payload)"
      @navigated="(payload) => emit('navigated', payload)"
      @control="(payload) => emit('control', payload)"
    />
    <div v-if="wsUrl && !interactive" class="bvp-lock" role="status">
      <span class="bvp-dot"></span>
      {{ controlLabel }}
    </div>
    <!-- Agent 光标 / 点击涟漪：与画面同坐标系，便于用户看清 Agent 正在操作哪里 -->
    <div v-if="cursor" class="bvp-cursor" :style="{ left: `${cursor.left}px`, top: `${cursor.top}px` }">
      <span class="bvp-cursor-dot"></span>
      <span :key="rippleKey" class="bvp-cursor-ring"></span>
    </div>
    <div v-if="actionLabel" class="bvp-action" role="status">{{ actionLabel }}</div>
  </div>
</template>

<script setup lang="ts">
/**
 * Agent 浏览器画面：复用 Sandbox Preview 的 Canvas/WebSocket 能力。
 *
 * 与 Preview 的区别：
 * - 数据来自 Agent Browser Session（/api/v2/browser/sessions/.../stream）；
 * - 非用户控制时覆盖一层提示，避免误操作与 Agent 争抢页面；
 * - 额外消费 Browser Service 的 action 事件，在画面上绘制 Agent 光标与点击涟漪；
 * - 组件卸载只断开画面，不关闭服务端会话（由 Backend 管理生命周期）。
 */
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'

import SandboxBrowserView from '@/features/preview/SandboxBrowserView.vue'

const props = defineProps<{
  wsUrl: string
  interactive: boolean
  controlOwner: 'none' | 'agent' | 'user'
}>()

const emit = defineEmits<{
  meta: [payload: { url: string; title: string }]
  error: [message: string]
  activity: [payload: Record<string, any>]
  tabs: [payload: { tabs: any[]; active_tab_id: string }]
  navigated: [payload: { url: string; tab_id: string }]
  control: [payload: Record<string, any>]
}>()

const controlLabel = computed(() => (
  props.controlOwner === 'user'
    ? '你可以直接操作浏览器'
    : 'Agent 正在操作 · 直接点击画面即可接管'
))

const ACTION_LABELS: Record<string, string> = {
  click: '点击', fill: '填写', press: '按键', select: '选择',
  scroll: '滚动页面', wait: '等待页面', navigate: '打开页面', upload: '上传文件',
}

const stage = ref<HTMLElement | null>(null)
const ratios = ref<{ x: number; y: number } | null>(null)
const cursor = ref<{ left: number; top: number } | null>(null)
const actionLabel = ref('')
const rippleKey = ref(0)
let hideTimer: number | undefined
let resizeObserver: ResizeObserver | undefined

function updateCursor() {
  const root = stage.value
  const canvas = root?.querySelector('canvas')
  if (!ratios.value || !root || !canvas) return
  const rootRect = root.getBoundingClientRect()
  const canvasRect = canvas.getBoundingClientRect()
  if (!canvasRect.width || !canvasRect.height) return
  cursor.value = {
    left: canvasRect.left - rootRect.left + ratios.value.x * canvasRect.width,
    top: canvasRect.top - rootRect.top + ratios.value.y * canvasRect.height,
  }
}

function labelFor(payload: Record<string, any>): string {
  const action = String(payload.action || '')
  const verb = ACTION_LABELS[action] || '操作'
  if (payload.phase === 'blocked') return '高风险动作已拦截，等待人工确认'
  const target = String(payload.label || '').trim().slice(0, 40)
  return target ? `${verb}「${target}」` : verb
}

function onActivity(payload: Record<string, any>) {
  emit('activity', payload)
  const x = Number(payload.x_ratio)
  const y = Number(payload.y_ratio)
  if (Number.isFinite(x) && Number.isFinite(y)) {
    ratios.value = { x, y }
    requestAnimationFrame(updateCursor)
  }
  const phase = String(payload.phase || '')
  if (phase === 'start' || phase === 'blocked') {
    actionLabel.value = labelFor(payload)
    rippleKey.value += 1
  } else if (phase === 'end' && payload.status && payload.status !== 'succeeded') {
    actionLabel.value = '动作未成功'
  }
  if (hideTimer) clearTimeout(hideTimer)
  hideTimer = window.setTimeout(() => {
    cursor.value = null
    actionLabel.value = ''
  }, phase === 'blocked' || payload.status === 'failed' ? 3200 : 2400)
}

onMounted(() => {
  const root = stage.value
  if (root && typeof ResizeObserver !== 'undefined') {
    resizeObserver = new ResizeObserver(() => updateCursor())
    resizeObserver.observe(root)
  }
})

onBeforeUnmount(() => {
  if (hideTimer) clearTimeout(hideTimer)
  resizeObserver?.disconnect()
  resizeObserver = undefined
})
</script>

<style scoped>
.browser-viewport { position: relative; width: 100%; height: 100%; min-height: 0; }
.bvp-lock {
  position: absolute; left: 50%; bottom: 12px; transform: translateX(-50%);
  display: inline-flex; align-items: center; gap: 6px;
  padding: 5px 12px; border-radius: 999px;
  font-size: 11.5px; color: #e8ecf5; background: rgba(20, 24, 33, .76);
  pointer-events: none; white-space: nowrap;
}
.bvp-dot {
  width: 7px; height: 7px; border-radius: 50%; background: #ffd166;
  box-shadow: 0 0 0 3px rgba(255, 209, 102, .18);
}
.bvp-cursor {
  position: absolute; width: 0; height: 0; margin: -4px 0 0 -4px;
  pointer-events: none; z-index: 4;
}
.bvp-cursor-dot {
  position: absolute; left: -5px; top: -5px; width: 10px; height: 10px;
  border-radius: 50%; background: #409eff; border: 2px solid #fff;
  box-shadow: 0 0 0 2px rgba(64, 158, 255, .45);
}
.bvp-cursor-ring {
  position: absolute; left: -6px; top: -6px; width: 12px; height: 12px;
  border-radius: 50%; border: 2px solid rgba(64, 158, 255, .95);
  animation: bvp-ripple .55s ease-out forwards;
}
.bvp-action {
  position: absolute; left: 50%; top: 10px; transform: translateX(-50%);
  max-width: calc(100% - 24px); padding: 4px 10px; border-radius: 999px;
  font-size: 11.5px; color: #e8ecf5; background: rgba(20, 24, 33, .78);
  pointer-events: none; white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
  z-index: 5;
}
@keyframes bvp-ripple {
  from { opacity: 1; transform: scale(1); }
  to { opacity: 0; transform: scale(3.4); }
}
@media (prefers-reduced-motion: reduce) {
  .bvp-cursor-ring { animation: none; opacity: .8; }
}
</style>
