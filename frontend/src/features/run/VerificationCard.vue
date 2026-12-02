<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { CircleAlert, CircleCheck, Download, ListChecks, LoaderCircle } from '@lucide/vue'
import { downloadRunZip } from '@/api/artifacts'
import { acceptanceApi, type AcceptanceGate, type DefectBrief } from '@/api/acceptance'
import UiButton from '@/components/ui/UiButton.vue'
import type { VerificationBlock } from './blocks'

const props = defineProps<{ report: VerificationBlock; runId?: string; projectId?: number | null }>()
const failed = computed(() => props.report.checks.filter(check => !check.passed))
const status = computed(() => {
  if (props.report.state === 'reworking') return '正在补齐'
  const labels: Record<string, string> = {
    passed: '验收通过', partial: '部分交付', unverified: '无法核验', failed: '未通过',
  }
  return labels[props.report.status || ''] || (props.report.state === 'passed' ? '验收通过' : '有未完成项')
})
const stateKey = computed(() => props.report.state === 'reworking'
  ? 'reworking'
  : (props.report.status || (props.report.state === 'passed' ? 'passed' : 'failed')))
const downloading = ref(false)
const error = ref('')
let request: AbortController | undefined

// 验收契约 / 缺陷（任务书 §3.6）：项目存在契约时在交付验收卡片内展示
// 测试统计、质量门禁、源码版本与未关闭缺陷；失败不影响运行结果展示。
const gate = ref<AcceptanceGate | null>(null)
const defects = ref<DefectBrief[]>([])
let loadedProjectId = 0
const SEVERITY_ORDER: Record<string, number> = {
  blocker: 0, critical: 1, major: 2, minor: 3, trivial: 4,
}
const visibleDefects = computed(() => [...defects.value]
  .sort((a, b) => (SEVERITY_ORDER[a.severity] ?? 9) - (SEVERITY_ORDER[b.severity] ?? 9))
  .slice(0, 6))
const gateLabel = computed(() => {
  const labels: Record<string, string> = { passed: '通过', blocked: '阻塞', failed: '未通过' }
  return labels[gate.value?.status || ''] || gate.value?.status || ''
})
const countsText = computed(() => {
  const counts = gate.value?.counts || {}
  return `通过 ${counts.passed || 0} · 失败 ${counts.failed || 0} · 阻塞 ${counts.blocked || 0}`
    + ` · 跳过 ${counts.skipped || 0} · 待执行 ${counts.pending || 0}`
})
const digestText = computed(() => gate.value?.source_digest?.slice(0, 12) || '')

async function loadAcceptance(projectId?: number | null) {
  if (!projectId || loadedProjectId === projectId) return
  loadedProjectId = projectId
  try {
    const [contracts, defectList] = await Promise.all([
      acceptanceApi.contracts(projectId),
      acceptanceApi.defects(projectId),
    ])
    defects.value = (defectList.items || [])
      .filter(item => !['verified', 'closed'].includes(item.status))
    const contract = contracts.items?.[0]
    if (contract) gate.value = await acceptanceApi.gate(contract.id)
  } catch {
    // 契约尚未建立、无权限或网络失败时保持静默，不干扰运行结果展示
  }
}

onMounted(() => loadAcceptance(props.projectId))
watch(() => props.projectId, id => loadAcceptance(id))

/** 产出文件汇总为一个 ZIP 下载（单文件获取走右侧文件面板，不再逐个列出下载） */
async function downloadZip() {
  if (downloading.value || !props.runId) return
  const controller = new AbortController()
  request = controller
  downloading.value = true
  error.value = ''
  try {
    await downloadRunZip(props.runId, `run-${props.runId}.zip`, controller.signal)
  } catch {
    if (!controller.signal.aborted) error.value = '打包下载失败，请重试。'
  } finally {
    if (!controller.signal.aborted) downloading.value = false
    request = undefined
  }
}

onBeforeUnmount(() => request?.abort())
</script>

<template>
  <section class="verification-card" aria-label="交付验收">
    <header class="verification-header">
      <ListChecks :size="17" aria-hidden="true" />
      <strong>交付验收</strong>
      <span class="verification-status" :data-state="stateKey" role="status">
        <LoaderCircle v-if="report.state === 'reworking'" class="verification-spinner" :size="14" aria-hidden="true" />
        <CircleCheck v-else-if="stateKey === 'passed'" :size="14" aria-hidden="true" />
        <CircleAlert v-else :size="14" aria-hidden="true" />
        {{ status }}<template v-if="report.rounds && report.state === 'reworking'"> · 第 {{ report.rounds }} 轮</template>
      </span>
    </header>
    <ul v-if="failed.length" class="verification-list" aria-label="待处理的验收项">
      <li v-for="check in failed" :key="check.id">{{ check.detail || '这项要求尚未核实' }}</li>
    </ul>
    <p v-if="report.state === 'incomplete' && report.stopReason === 'external_operation'" class="verification-note">
      本次执行已有外部操作回执或待核对记录，请核对后再决定是否继续。
    </p>
    <div v-if="gate || defects.length" class="acceptance-summary" aria-label="验收契约与缺陷">
      <div class="acceptance-head">
        <strong>验收契约</strong>
        <span v-if="gate">{{ gate.task_key }}</span>
        <span v-if="gate" class="acceptance-gate" :data-state="gate.status">{{ gateLabel }}</span>
        <code v-if="digestText">源码 {{ digestText }}</code>
      </div>
      <p v-if="gate" class="acceptance-counts">
        {{ countsText }} · 强制项 {{ gate.required_passed }}/{{ gate.required_total }}
      </p>
      <ul v-if="visibleDefects.length" class="acceptance-defects" aria-label="未关闭缺陷">
        <li v-for="item in visibleDefects" :key="item.defect_id">
          <span class="defect-severity" :data-severity="item.severity">{{ item.severity }}</span>
          <span class="defect-status" :data-state="item.status">{{ item.status }}</span>
          <span class="defect-title">{{ item.title }}</span>
        </li>
      </ul>
      <p v-if="gate?.failures?.length" class="acceptance-failures" role="status">
        {{ gate.failures.slice(0, 3).join('；') }}
      </p>
    </div>
    <div v-if="report.artifacts.length" class="verification-deliverables">
      <UiButton v-if="runId" size="sm" variant="primary" aria-label="打包下载全部产出文件"
        :loading="downloading" :disabled="downloading" @click="downloadZip">
        <Download v-if="!downloading" aria-hidden="true" />下载全部（ZIP）
      </UiButton>
      <details class="verification-names">
        <summary>已交付 {{ report.artifacts.length }} 个文件</summary>
        <ul aria-label="产出文件">
          <li v-for="file in report.artifacts" :key="file.url"><code>{{ file.name }}</code></li>
        </ul>
      </details>
    </div>
    <p v-if="error" class="verification-note" role="alert">{{ error }}</p>
  </section>
</template>

<style scoped>
.verification-card { border: var(--ui-line); border-radius: var(--ui-radius-md); overflow: hidden; color: var(--ui-text); }
.verification-header { display: flex; align-items: center; flex-wrap: wrap; gap: 7px; padding: 9px 12px; background: var(--ui-subtle); font-size: 13px; }
.verification-header > svg { color: var(--ui-accent); }
.verification-status { display: flex; align-items: center; gap: 4px; margin-inline-start: auto; color: var(--ui-info); font-size: 12px; }
.verification-status[data-state='passed'] { color: var(--ui-success); }
.verification-status[data-state='partial'] { color: var(--ui-warning); }
.verification-status[data-state='unverified'] { color: var(--ui-info); }
.verification-status[data-state='failed'], .verification-status[data-state='incomplete'] { color: var(--ui-warning); }
.verification-list { margin: 0; padding: 8px 12px 8px 29px; color: var(--ui-secondary); overflow-wrap: anywhere; font-size: 13px; }
.verification-list li + li { margin-top: 3px; }
.verification-note { padding: 6px 12px; font-size: 12px; color: var(--ui-secondary); }
.verification-note[role='alert'] { color: var(--ui-danger); }
.acceptance-summary { padding: 8px 12px; border-top: var(--ui-line); font-size: 12px; color: var(--ui-secondary); }
.acceptance-head { display: flex; align-items: center; flex-wrap: wrap; gap: 6px 10px; color: var(--ui-text); }
.acceptance-gate { padding: 0 6px; border-radius: var(--ui-radius-sm); background: var(--ui-subtle); }
.acceptance-gate[data-state='passed'] { color: var(--ui-success); }
.acceptance-gate[data-state='blocked'], .acceptance-gate[data-state='failed'] { color: var(--ui-warning); }
.acceptance-head code { font-family: var(--ui-font-mono); font-size: 11px; color: var(--ui-secondary); }
.acceptance-counts { margin: 4px 0 0; }
.acceptance-defects { margin: 6px 0 0; padding: 0; list-style: none; }
.acceptance-defects li { display: flex; align-items: baseline; gap: 6px; padding: 2px 0; }
.defect-severity { flex: none; padding: 0 5px; border-radius: var(--ui-radius-sm); background: var(--ui-subtle); text-transform: uppercase; font-size: 10px; }
.defect-severity[data-severity='blocker'], .defect-severity[data-severity='critical'] { color: var(--ui-danger); }
.defect-severity[data-severity='major'] { color: var(--ui-warning); }
.defect-status { flex: none; font-size: 11px; }
.defect-title { overflow-wrap: anywhere; }
.acceptance-failures { margin: 6px 0 0; color: var(--ui-warning); overflow-wrap: anywhere; }
.verification-deliverables {
  display: flex; align-items: center; flex-wrap: wrap; gap: 8px 12px;
  padding: 9px 12px; border-top: var(--ui-line);
}
.verification-names { flex: 1 1 160px; min-width: 0; font-size: 12px; color: var(--ui-secondary); }
.verification-names summary { cursor: pointer; list-style: none; }
.verification-names summary::-webkit-details-marker { display: none; }
.verification-names summary:hover { color: var(--ui-text); }
.verification-names ul { margin: 4px 0 0; padding: 0; list-style: none; }
.verification-names li { padding: 2px 0; overflow-wrap: anywhere; }
.verification-names code { font-family: var(--ui-font-mono); font-size: 11px; }
.verification-spinner { animation: verification-spin .9s linear infinite; }
@keyframes verification-spin { to { transform: rotate(360deg); } }
@media (prefers-reduced-motion: reduce) { .verification-spinner { animation: none; } }
</style>
