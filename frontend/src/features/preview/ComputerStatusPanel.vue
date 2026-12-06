<template>
  <section v-if="visible" class="csp-root">
    <header class="csp-head">
      <div class="csp-title">
        <strong>项目电脑</strong>
        <span v-if="snapshot" class="csp-sub">
          {{ snapshot.template?.name || '未绑定模板' }} · G{{ snapshot.sandbox_generation ?? '-' }}
        </span>
      </div>
      <div class="csp-actions">
        <el-button size="small" :loading="loading" @click="refresh">刷新</el-button>
        <el-button size="small" :loading="probing" @click="probe">重探能力</el-button>
        <el-button size="small" @click="$emit('close')">收起</el-button>
      </div>
    </header>

    <div v-if="error" class="csp-error">{{ error }}</div>

    <div v-if="snapshot" class="csp-body">
      <div class="csp-row">
        <span>运行状态</span>
        <el-tag :type="healthType" size="small">{{ snapshot.runtime_health || 'unknown' }}</el-tag>
        <el-tag size="small" effect="plain">{{ snapshot.observed_state }}</el-tag>
        <el-button
          v-if="snapshot.sandbox_id && !snapshot.container_ready" size="small" type="primary" plain
          :loading="wakeLoading" @click="wakeComputer"
        >唤醒</el-button>
      </div>
      <div class="csp-row">
        <span>镜像</span>
        <code class="csp-code">{{ shortImage }}</code>
      </div>
      <div class="csp-row">
        <span>控制权</span>
        <el-tag size="small" :type="controlType">
          {{ controlLabel }}
        </el-tag>
        <el-button
          v-if="controlOwner !== 'user'" size="small" type="warning" plain
          :loading="controlling" @click="takeover"
        >接管</el-button>
        <el-button
          v-else size="small" type="success" plain
          :loading="controlling" @click="release"
        >交还</el-button>
      </div>

      <div class="csp-caps">
        <span class="csp-label">能力</span>
        <div class="csp-chips">
          <el-tag
            v-for="item in capabilityItems" :key="item.name" size="small"
            :type="item.type" effect="plain"
          >{{ item.name }}</el-tag>
          <span v-if="!capabilityItems.length" class="csp-muted">尚未探测</span>
        </div>
      </div>

      <div class="csp-footer">
        <el-button size="small" :loading="desktopLoading" @click="openDesktop">
          打开桌面（noVNC）
        </el-button>
        <el-button size="small" :loading="terminalLoading" @click="openTerminal">
          打开终端
        </el-button>
        <span class="csp-muted">
          桌面与项目浏览器位于同一台 Computer；接管后 Agent 键鼠输入暂停。
        </span>
      </div>
    </div>
    <div v-else-if="loading" class="csp-muted csp-pad">正在读取 Computer 状态…</div>
  </section>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'

import { computerApi, type ComputerSnapshot } from '@/api/computer'

const props = defineProps<{
  visible: boolean
  workspaceId: number | null
}>()

defineEmits<{ close: [] }>()

const snapshot = ref<ComputerSnapshot | null>(null)
const loading = ref(false)
const probing = ref(false)
const controlling = ref(false)
const desktopLoading = ref(false)
const terminalLoading = ref(false)
const wakeLoading = ref(false)
const error = ref('')

const controlOwner = computed(() => snapshot.value?.control?.controller_type || 'none')
const controlLabel = computed(() => {
  if (controlOwner.value === 'user') return '用户接管'
  if (controlOwner.value === 'agent') return 'Agent 控制'
  return '空闲'
})
const controlType = computed(() => {
  if (controlOwner.value === 'user') return 'warning'
  if (controlOwner.value === 'agent') return 'success'
  return 'info'
})
const healthType = computed(() => {
  const value = snapshot.value?.runtime_health
  if (value === 'healthy') return 'success'
  if (value === 'degraded') return 'warning'
  if (value === 'unhealthy') return 'danger'
  return 'info'
})
const shortImage = computed(() => {
  const image = snapshot.value?.template?.image || ''
  const digest = snapshot.value?.template?.image_digest || ''
  return digest ? `${image.split('@')[0]}@${digest.slice(0, 19)}…` : image || '-'
})
const capabilityItems = computed(() => {
  const healthy = snapshot.value?.capabilities?.healthy || {}
  const declared = snapshot.value?.capabilities?.declared || {}
  const items: { name: string; type: 'success' | 'danger' | 'info' }[] = []
  for (const [name, enabled] of Object.entries(declared)) {
    if (!enabled) continue
    const state = healthy[name]
    items.push({
      name,
      type: state?.status === 'available' ? 'success'
        : (state ? 'danger' : 'info'),
    })
  }
  return items
})

async function refresh() {
  if (!props.workspaceId) return
  loading.value = true
  error.value = ''
  try {
    snapshot.value = await computerApi.get(props.workspaceId)
  } catch (exc: any) {
    error.value = exc?.response?.data?.message || exc?.message || '读取 Computer 状态失败'
  } finally {
    loading.value = false
  }
}

async function probe() {
  if (!props.workspaceId) return
  probing.value = true
  try {
    const caps = await computerApi.probe(props.workspaceId)
    if (snapshot.value) snapshot.value.capabilities = caps
    ElMessage.success('能力探测完成')
  } catch (exc: any) {
    error.value = exc?.response?.data?.message || exc?.message || '能力探测失败'
  } finally {
    probing.value = false
  }
}

async function takeover() {
  if (!props.workspaceId) return
  controlling.value = true
  try {
    await computerApi.takeover(props.workspaceId)
    await refresh()
  } catch (exc: any) {
    ElMessage.error(exc?.response?.data?.message || '接管失败')
  } finally {
    controlling.value = false
  }
}

async function release() {
  if (!props.workspaceId) return
  const token = snapshot.value?.control?.lease_token || 0
  controlling.value = true
  try {
    await computerApi.release(props.workspaceId, token)
    await refresh()
  } catch (exc: any) {
    ElMessage.error(exc?.response?.data?.message || '交还失败')
  } finally {
    controlling.value = false
  }
}

async function openDesktop() {
  if (!props.workspaceId) return
  desktopLoading.value = true
  try {
    const ticket = await computerApi.issueTicket(props.workspaceId, 'desktop')
    const url = `${ticket.gateway_path}/vnc/index.html?ticket=${encodeURIComponent(ticket.ticket)}`
    window.open(url, '_blank', 'noopener')
  } catch (exc: any) {
    ElMessage.error(exc?.response?.data?.message || '桌面票据签发失败')
  } finally {
    desktopLoading.value = false
  }
}

async function openTerminal() {
  if (!props.workspaceId) return
  terminalLoading.value = true
  try {
    const session = await computerApi.terminal(props.workspaceId)
    const ticket = await computerApi.issueTicket(props.workspaceId, 'terminal')
    const separator = session.terminal_path.includes('?') ? '&' : '?'
    const url = `${ticket.gateway_path}${session.terminal_path}` +
      `${separator}ticket=${encodeURIComponent(ticket.ticket)}`
    window.open(url, '_blank', 'noopener')
  } catch (exc: any) {
    ElMessage.error(exc?.response?.data?.message || '终端会话创建失败')
  } finally {
    terminalLoading.value = false
  }
}

async function wakeComputer() {
  if (!props.workspaceId) return
  wakeLoading.value = true
  try {
    const data = await computerApi.wake(props.workspaceId)
    if (data.snapshot) snapshot.value = data.snapshot
    ElMessage.success(data.woken ? '已请求唤醒，正在启动 Computer' : 'Computer 已就绪')
    if (data.woken) {
      window.setTimeout(() => { void refresh() }, 2000)
    }
  } catch (exc: any) {
    ElMessage.error(exc?.response?.data?.message || '唤醒 Computer 失败')
  } finally {
    wakeLoading.value = false
  }
}

watch(
  () => [props.visible, props.workspaceId] as const,
  ([visible]) => { if (visible) void refresh() },
  { immediate: true },
)
</script>

<style scoped>
.csp-root {
  border-top: 1px solid var(--el-border-color-lighter);
  padding: 10px 12px;
  background: var(--el-fill-color-blank);
  font-size: 12px;
}
.csp-head {
  display: flex; align-items: center; justify-content: space-between; gap: 8px;
}
.csp-title { display: flex; align-items: baseline; gap: 8px; }
.csp-sub { color: var(--el-text-color-secondary); }
.csp-actions { display: flex; gap: 6px; }
.csp-body { margin-top: 8px; display: flex; flex-direction: column; gap: 6px; }
.csp-row { display: flex; align-items: center; gap: 8px; }
.csp-row > span:first-child { width: 64px; color: var(--el-text-color-secondary); }
.csp-code { font-size: 11px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.csp-caps { display: flex; gap: 8px; align-items: flex-start; }
.csp-label { width: 64px; color: var(--el-text-color-secondary); flex: none; }
.csp-chips { display: flex; flex-wrap: wrap; gap: 4px; }
.csp-footer { display: flex; align-items: center; gap: 8px; margin-top: 4px; }
.csp-muted { color: var(--el-text-color-secondary); font-size: 11px; }
.csp-pad { padding: 8px 0; }
.csp-error { margin-top: 8px; color: var(--el-color-danger); }
</style>
