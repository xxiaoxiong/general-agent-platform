<template>
  <div class="browser-toolbar">
    <div class="bt-nav">
      <button type="button" class="bt-icon" title="后退" aria-label="后退"
        :disabled="busy" @click="emit('back')">←</button>
      <button type="button" class="bt-icon" title="前进" aria-label="前进"
        :disabled="busy" @click="emit('forward')">→</button>
      <button type="button" class="bt-icon" title="刷新" aria-label="刷新"
        :disabled="busy" @click="emit('reload')">↻</button>
    </div>
    <div class="bt-address" :title="url">
      <span class="bt-url">{{ url || 'about:blank' }}</span>
      <span v-if="title" class="bt-page-title">{{ title }}</span>
    </div>
    <div class="bt-control">
      <button v-if="controlOwner !== 'user'" type="button" class="bt-action primary"
        :disabled="busy" @click="emit('takeover')">接管浏览器</button>
      <button v-else type="button" class="bt-action" :disabled="busy" @click="emit('release')">
        交还 Agent
      </button>
      <button type="button" class="bt-action danger" :disabled="busy" @click="emit('close')">
        关闭会话
      </button>
    </div>
  </div>
</template>

<script setup lang="ts">
defineProps<{
  url: string
  title: string
  controlOwner: 'none' | 'agent' | 'user'
  interactive: boolean
  busy: boolean
}>()

const emit = defineEmits<{
  back: []
  forward: []
  reload: []
  takeover: []
  release: []
  close: []
}>()
</script>

<style scoped>
.browser-toolbar {
  display: flex; align-items: center; gap: 8px; padding: 6px 10px;
  border-bottom: 1px solid var(--ui-border, #e4e7ed);
  background: var(--ui-surface, #fff);
}
.bt-nav { display: flex; gap: 2px; }
.bt-icon {
  width: 26px; height: 26px; border: 1px solid var(--ui-border, #dcdfe6);
  border-radius: 6px; background: transparent; cursor: pointer; font-size: 13px;
  color: var(--ui-text-secondary, #606266);
}
.bt-icon:disabled { opacity: .4; cursor: not-allowed; }
.bt-address {
  flex: 1; min-width: 0; display: flex; align-items: baseline; gap: 8px;
  padding: 4px 10px; border-radius: 6px; background: var(--ui-fill, #f5f7fa);
  font-size: 12px; overflow: hidden;
}
.bt-url {
  flex: 0 1 auto; max-width: 60%; overflow: hidden; text-overflow: ellipsis;
  white-space: nowrap; color: var(--ui-text, #303133);
}
.bt-page-title {
  flex: 1 1 auto; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
  color: var(--ui-text-secondary, #909399);
}
.bt-control { display: flex; gap: 6px; }
.bt-action {
  padding: 5px 10px; border-radius: 6px; cursor: pointer; font-size: 12px;
  border: 1px solid var(--ui-border, #dcdfe6); background: transparent;
  color: var(--ui-text, #303133); white-space: nowrap;
}
.bt-action.primary {
  background: var(--ui-accent, #409eff); border-color: var(--ui-accent, #409eff);
  color: #fff;
}
.bt-action.danger { color: #c45656; border-color: #f3c4c4; }
.bt-action:disabled { opacity: .5; cursor: not-allowed; }
</style>
