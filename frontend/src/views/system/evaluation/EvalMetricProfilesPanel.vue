<template>
  <el-tab-pane label="指标档案" name="metric-profiles">
    <div class="toolbar">
      <span class="hint">
        Metric Profile 决定评测指标、阈值与硬门禁；发布后不可变，Campaign 创建时固定版本。
      </span>
      <UiButton variant="primary" @click="openCreate">新建 Profile</UiButton>
    </div>
    <div class="data-surface">
      <el-table :data="profiles" v-loading="sectionLoading" size="small" empty-text="暂无指标档案">
        <el-table-column prop="key" label="Key" min-width="170" show-overflow-tooltip />
        <el-table-column prop="name" label="名称" min-width="140" show-overflow-tooltip />
        <el-table-column label="类型" width="90">
          <template #default="{ row }">
            <el-tag size="small" :type="row.builtin ? 'info' : 'success'">
              {{ row.builtin ? '内置' : '自定义' }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="适用任务" min-width="180" show-overflow-tooltip>
          <template #default="{ row }">{{ (row.task_types || []).join('、') || '通用' }}</template>
        </el-table-column>
        <el-table-column label="最新版本" width="170">
          <template #default="{ row }">
            <template v-if="row.latest_version">
              v{{ row.latest_version.version_no }} · {{ row.latest_version.metrics_count }} 个指标
              <div class="hint">{{ formatDate(row.latest_version.published_at) }}</div>
            </template>
            <span v-else class="hint">未发布</span>
          </template>
        </el-table-column>
        <el-table-column prop="description" label="说明" min-width="200" show-overflow-tooltip />
        <el-table-column label="操作" width="190">
          <template #default="{ row }">
            <el-button size="small" link type="primary" @click="view(row as EvalMetricProfile)">详情</el-button>
            <el-button size="small" link @click="openPublish(row as EvalMetricProfile)">发布版本</el-button>
          </template>
        </el-table-column>
      </el-table>
    </div>

    <el-dialog v-model="detailVisible" title="Metric Profile 详情" width="820px">
      <template v-if="detail">
        <div class="detail-meta">
          <span><b>{{ detail.name }}</b>（{{ detail.key }}）</span>
          <el-tag size="small" :type="detail.builtin ? 'info' : 'success'">
            {{ detail.builtin ? '内置' : '自定义' }}
          </el-tag>
        </div>
        <p class="hint">{{ detail.description || '无说明' }}</p>
        <el-table :data="detailVersions" size="small" stripe max-height="220">
          <el-table-column prop="version_no" label="版本" width="80" />
          <el-table-column prop="metrics_count" label="指标数" width="90" />
          <el-table-column prop="digest" label="Digest" min-width="240" show-overflow-tooltip />
          <el-table-column label="发布时间" min-width="150">
            <template #default="{ row }">{{ formatDate(row.published_at) }}</template>
          </el-table-column>
        </el-table>
        <h4>最新指标配置</h4>
        <el-table :data="detailMetrics" size="small" stripe max-height="260">
          <el-table-column prop="key" label="指标 Key" min-width="150" />
          <el-table-column prop="engine" label="引擎" width="100" />
          <el-table-column prop="metric" label="Metric" min-width="180" show-overflow-tooltip />
          <el-table-column label="必需" width="70">
            <template #default="{ row }">{{ row.required ? '是' : '否' }}</template>
          </el-table-column>
          <el-table-column label="阈值" width="80">
            <template #default="{ row }">{{ row.threshold ?? '-' }}</template>
          </el-table-column>
          <el-table-column label="前置证据" min-width="180" show-overflow-tooltip>
            <template #default="{ row }">{{ (row.preconditions || []).join('、') || '-' }}</template>
          </el-table-column>
        </el-table>
      </template>
    </el-dialog>

    <el-dialog v-model="dialogVisible" :title="editing ? '发布 Profile 新版本' : '新建 Metric Profile'" width="720px">
      <el-form v-if="!editing" :model="form" label-width="100px">
        <el-form-item label="Key" required>
          <el-input v-model="form.key" maxlength="64" placeholder="如 agent_custom_v1" />
        </el-form-item>
        <el-form-item label="名称" required>
          <el-input v-model="form.name" maxlength="120" />
        </el-form-item>
        <el-form-item label="说明">
          <el-input v-model="form.description" type="textarea" :rows="2" />
        </el-form-item>
        <el-form-item label="适用任务">
          <el-select v-model="form.task_types" multiple style="width:100%" placeholder="空=通用">
            <el-option v-for="(label, key) in taskTypeText" :key="key" :label="label" :value="key" />
          </el-select>
        </el-form-item>
      </el-form>
      <el-form label-width="100px">
        <el-form-item label="Metrics JSON" required>
          <el-input v-model="form.metricsText" type="textarea" :rows="14" spellcheck="false" />
          <div class="hint">
            字段：key / engine(deepeval|platform|custom) / metric / enabled / required /
            threshold(0~1) / params / preconditions / primary。
          </div>
        </el-form-item>
        <el-form-item label="硬门禁 JSON">
          <el-input v-model="form.hardGatesText" type="textarea" :rows="3" spellcheck="false" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="submit">保存</el-button>
      </template>
    </el-dialog>
  </el-tab-pane>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { ElMessage } from 'element-plus'
import UiButton from '@/components/ui/UiButton.vue'
import {
  evaluationApi, type EvalMetricProfile, type EvalMetricSpec,
} from '@/api/evaluation'
import { formatDate, taskTypeText } from './shared'

defineProps<{ sectionLoading: boolean }>()

const SAMPLE_METRICS = JSON.stringify([
  {
    key: 'task_completion', engine: 'deepeval', metric: 'TaskCompletionMetric',
    enabled: true, required: true, threshold: null, params: {},
    preconditions: [], metric_version: '1', primary: true,
  },
  {
    key: 'step_efficiency', engine: 'deepeval', metric: 'StepEfficiencyMetric',
    enabled: true, required: false, threshold: null, params: {},
    preconditions: [], metric_version: '1',
  },
], null, 2)

const profiles = ref<EvalMetricProfile[]>([])
const detail = ref<EvalMetricProfile | null>(null)
const detailVersions = ref<any[]>([])
const detailVisible = ref(false)
const dialogVisible = ref(false)
const saving = ref(false)
const editing = ref<EvalMetricProfile | null>(null)
const form = ref({
  key: '', name: '', description: '', task_types: [] as string[],
  metricsText: SAMPLE_METRICS, hardGatesText: '[]',
})

const detailMetrics = computed<EvalMetricSpec[]>(() => {
  const snapshot = detail.value?.latest_snapshot || {}
  return (snapshot.metrics || []) as EvalMetricSpec[]
})

async function loadAll() {
  const response = await evaluationApi.listMetricProfiles()
  profiles.value = response.items
}

function parseJson(text: string, label: string) {
  try {
    return JSON.parse(text)
  } catch (error: any) {
    ElMessage.error(`${label} JSON 解析失败：${error?.message || error}`)
    throw error
  }
}

function openCreate() {
  editing.value = null
  form.value = {
    key: '', name: '', description: '', task_types: [],
    metricsText: SAMPLE_METRICS, hardGatesText: '[]',
  }
  dialogVisible.value = true
}

async function openPublish(row: EvalMetricProfile) {
  editing.value = row
  try {
    const response = await evaluationApi.getMetricProfile(row.id)
    const snapshot = response.latest_snapshot || {}
    form.value = {
      key: row.key, name: row.name, description: row.description || '',
      task_types: [...(row.task_types || [])],
      metricsText: JSON.stringify(snapshot.metrics || [], null, 2),
      hardGatesText: JSON.stringify(snapshot.hard_gates || [], null, 2),
    }
  } catch {
    form.value.metricsText = SAMPLE_METRICS
  }
  dialogVisible.value = true
}

async function view(row: EvalMetricProfile) {
  detail.value = await evaluationApi.getMetricProfile(row.id)
  detailVersions.value = detail.value.versions || []
  detailVisible.value = true
}

async function submit() {
  const metrics = parseJson(form.value.metricsText, 'Metrics') as EvalMetricSpec[]
  const hardGates = parseJson(form.value.hardGatesText, '硬门禁') as Array<Record<string, any>>
  if (!Array.isArray(metrics) || !metrics.length) {
    ElMessage.warning('至少配置一个指标')
    return
  }
  if (!editing.value && (!form.value.key.trim() || !form.value.name.trim())) {
    ElMessage.warning('请填写 Key 与名称')
    return
  }
  saving.value = true
  try {
    if (editing.value) {
      await evaluationApi.publishMetricProfileVersion(editing.value.id, {
        name: form.value.name || undefined,
        description: form.value.description,
        metrics, hard_gates: hardGates,
      })
      ElMessage.success('已发布新版本')
    } else {
      await evaluationApi.createMetricProfile({
        key: form.value.key.trim(),
        name: form.value.name.trim(),
        description: form.value.description,
        task_types: form.value.task_types,
        metrics, hard_gates: hardGates,
      })
      ElMessage.success('已创建')
    }
    dialogVisible.value = false
    await loadAll()
  } finally {
    saving.value = false
  }
}

defineExpose({ loadAll })
</script>

<style scoped>
.toolbar { display: flex; gap: var(--ui-space-2); align-items: center; margin-bottom: var(--ui-space-3); flex-wrap: wrap; }
.hint { color: var(--ui-muted); font-size: var(--ui-size-sm); }
.detail-meta { display: flex; align-items: center; gap: var(--ui-space-2); margin-bottom: var(--ui-space-2); }
h4 { margin: var(--ui-space-4) 0 var(--ui-space-2); }
</style>
