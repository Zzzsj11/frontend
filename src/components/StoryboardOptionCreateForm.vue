<script setup lang="ts">
import { onMounted, ref } from 'vue'
import {
  createStoryboardOption,
  type StoryboardOptionKind,
  type StoryboardOptionItem,
} from '../api/adminStoryboardOptions'
import AppIcon from './AppIcon.vue'
const props = defineProps<{
  kind: StoryboardOptionKind
  kindLabel: string
  parentId: string | null
  parentName: string
}>()
const emit = defineEmits<{
  saved: [item: StoryboardOptionItem]
  cancel: []
  error: [reason: string]
}>()
const busy = defineModel<boolean>('busy', { required: true })
const input = ref<HTMLInputElement>()
const addingName = ref('')
onMounted(() => input.value?.focus())
const submitAdd = async () => {
  const name = addingName.value.trim()
  if (!name || busy.value) return
  busy.value = true
  emit('error', '')
  try {
    const created = await createStoryboardOption({
      kind: props.kind,
      parentId: props.parentId,
      name,
    })
    emit('saved', created)
  } catch (e) {
    emit('error', e instanceof Error ? e.message : '新增失败')
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <div class="inline-form" :class="{ embedded: parentId !== null }">
    <span class="form-label">新增到「{{ parentName }}」：</span>
    <input
      ref="input"
      v-model="addingName"
      class="name-input"
      :placeholder="`请输入${kindLabel}名称`"
      maxlength="60"
      @keyup.enter="submitAdd"
      @keyup.esc="emit('cancel')"
    />
    <button class="op-btn primary" :disabled="busy || !addingName.trim()" @click="submitAdd">
      <AppIcon name="check" :size="13" /> 保存
    </button>
    <button class="op-btn" :disabled="busy" @click="emit('cancel')">
      <AppIcon name="close" :size="13" /> 取消
    </button>
  </div>
</template>

<style scoped>
.inline-form {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 10px 12px;
  margin-bottom: 12px;
  border: 1px dashed var(--primary);
  border-radius: var(--radius-sm);
  background: var(--primary-light);
}
.inline-form.embedded {
  margin-bottom: 0;
}
.form-label {
  font-size: var(--font-md);
  color: var(--text);
  white-space: nowrap;
}
.name-input {
  border: 1px solid var(--border-dark);
  border-radius: var(--radius-sm);
  padding: 6px 10px;
  font-size: var(--font-md);
  min-width: 180px;
}
.name-input:focus {
  outline: none;
  border-color: var(--primary);
}
.op-btn {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  border: 1px solid var(--border-dark);
  background: var(--surface);
  border-radius: var(--radius-sm);
  padding: 4px 8px;
  margin-right: 6px;
  font-size: var(--font-sm);
  color: var(--text-secondary);
  cursor: pointer;
  transition:
    border-color 0.15s,
    color 0.15s,
    background 0.15s;
}
.op-btn:hover:not(:disabled) {
  color: var(--primary);
  border-color: var(--primary);
  background: var(--primary-light);
}
.op-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}
.op-btn.primary {
  color: var(--primary);
  border-color: var(--primary);
}
</style>
