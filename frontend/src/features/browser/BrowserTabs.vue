<template>
  <div v-if="tabs.length" class="browser-tabs" role="tablist" aria-label="浏览器标签页">
    <button
      v-for="tab in tabs" :key="tab.tab_id" type="button" role="tab"
      class="bt-tab" :class="{ active: tab.active }" :aria-selected="tab.active"
      :title="tab.title || tab.url" @click="emit('select', tab.tab_id)"
    >
      <span class="bt-title">{{ tab.title || tab.url || '新标签页' }}</span>
    </button>
  </div>
</template>

<script setup lang="ts">
import type { BrowserTab } from '@/api/browser'

defineProps<{ tabs: BrowserTab[] }>()
const emit = defineEmits<{ select: [tabId: string] }>()
</script>

<style scoped>
.browser-tabs {
  display: flex; align-items: center; gap: 4px; padding: 4px 8px;
  overflow-x: auto; border-bottom: 1px solid var(--ui-border, #e4e7ed);
  background: var(--ui-surface, #fff);
}
.bt-tab {
  max-width: 200px; padding: 4px 10px; border: 1px solid transparent;
  border-radius: 6px; background: transparent; font-size: 12px; cursor: pointer;
  color: var(--ui-text-secondary, #606266); white-space: nowrap;
  overflow: hidden; text-overflow: ellipsis;
}
.bt-tab:hover { background: var(--ui-fill, #f5f7fa); }
.bt-tab.active {
  background: var(--ui-fill, #f5f7fa);
  border-color: var(--ui-border, #dcdfe6);
  color: var(--ui-text, #303133);
}
.bt-title { display: block; overflow: hidden; text-overflow: ellipsis; }
</style>
