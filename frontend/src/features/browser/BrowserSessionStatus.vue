<template>
  <div class="browser-status" :class="`is-${tone}`" role="status">
    <span class="bs-dot"></span>
    <span class="bs-label">{{ label }}</span>
    <span v-if="session" class="bs-meta">
      {{ session.mode === 'agent' ? '公网浏览器' : 'Preview' }}
      <template v-if="session.control_owner === 'user'"> · 用户控制</template>
      <template v-else-if="session.control_owner === 'agent'"> · Agent 控制</template>
      <template v-else> · 空闲</template>
    </span>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'

import type { BrowserSessionView } from '@/api/browser'

const props = defineProps<{ session: BrowserSessionView | null; error?: string; activity?: string }>()

const labelMap: Record<string, string> = {
  created: '准备中',
  starting: '启动中',
  ready: '已就绪',
  agent_running: 'Agent 正在操作',
  user_takeover: '用户接管中',
  waiting_approval: '等待确认',
  interrupted: '会话已中断',
  closed: '已关闭',
  expired: '已过期',
  failed: '会话失败',
}

const tone = computed(() => {
  if (props.error) return 'error'
  if (props.activity) return 'active'
  const status = props.session?.status || ''
  if (['failed', 'interrupted', 'expired', 'closed'].includes(status)) return 'error'
  if (status === 'user_takeover') return 'warn'
  if (status === 'agent_running') return 'active'
  return 'idle'
})

const label = computed(() => {
  if (props.error) return props.error
  if (props.activity) return props.activity
  return labelMap[props.session?.status || ''] || '未连接'
})
</script>

<style scoped>
.browser-status {
  display: flex; align-items: center; gap: 6px; padding: 4px 10px;
  font-size: 11.5px; color: var(--ui-text-secondary, #606266);
  background: var(--ui-fill, #f5f7fa);
  border-bottom: 1px solid var(--ui-border, #e4e7ed);
}
.bs-dot { width: 7px; height: 7px; border-radius: 50%; background: #a8abb2; }
.is-active .bs-dot { background: #409eff; }
.is-warn .bs-dot { background: #e6a23c; }
.is-error .bs-dot { background: #f56c6c; }
.is-error .bs-label { color: #c45656; }
.bs-meta { margin-left: auto; opacity: .8; }
</style>
