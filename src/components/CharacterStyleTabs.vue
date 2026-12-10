<script setup lang="ts">
import { computed, ref } from 'vue'
import { useProjectStore } from '../stores/project'
import AppIcon from './AppIcon.vue'
import { confirmDialog } from '../composables/useConfirmDialog'
const activeStyle = defineModel<string>({ required: true })
const store = useProjectStore()
const styles = computed(() => ['全部', ...store.allDhStyles])
// 风格分类管理：增删改查（分类独立于数字人存在，重命名/删除会同步更新所属数字人）
const styleManaging = ref(false)
const styleAdding = ref(false)
const styleNewName = ref('')
const styleEditingName = ref<string | null>(null)
const styleEditValue = ref('')

// 行内输入框挂载时自动聚焦选中
const autoFocus = (el: unknown) => {
  if (el instanceof HTMLInputElement) {
    el.focus()
    el.select()
  }
}

const toggleStyleManaging = () => {
  styleManaging.value = !styleManaging.value
  styleEditingName.value = null
  styleAdding.value = false
}

const confirmAddStyle = () => {
  const name = styleNewName.value.trim()
  if (name) store.addDhStyle(name)
  styleAdding.value = false
  styleNewName.value = ''
}

const cancelAddStyle = () => {
  styleNewName.value = ''
  styleAdding.value = false
}

const startRenameStyle = (s: string) => {
  styleEditingName.value = s
  styleEditValue.value = s
}

const confirmRenameStyle = async () => {
  const oldName = styleEditingName.value
  if (!oldName) return
  styleEditingName.value = null
  const newName = styleEditValue.value.trim()
  if (newName && newName !== oldName && (await store.renameDhStyle(oldName, newName))) {
    if (activeStyle.value === oldName) activeStyle.value = newName
  }
}

const cancelRenameStyle = () => {
  styleEditingName.value = null
}

const removeStyle = async (s: string) => {
  const count = store.digitalHumans.filter((d) => d.style === s).length
  const msg = count
    ? `确定删除分类「${s}」？该分类下的 ${count} 个数字人将归入「未分类」`
    : `确定删除分类「${s}」？`
  if (
    !(await confirmDialog({
      title: '删除风格分类',
      message: msg,
      confirmText: '删除',
      danger: true,
    }))
  )
    return
  store.deleteDhStyle(s)
  if (activeStyle.value === s) activeStyle.value = '全部'
}
</script>

<template>
  <div class="style-tabs">
    <template v-for="s in styles" :key="s">
      <span v-if="styleEditingName === s" class="style-tab style-edit">
        <input
          :ref="autoFocus"
          v-model="styleEditValue"
          class="style-edit-input"
          @keyup.enter="confirmRenameStyle"
          @keyup.esc="cancelRenameStyle"
          @blur="confirmRenameStyle"
        />
      </span>
      <button
        v-else
        class="style-tab"
        :class="{ active: activeStyle === s, managing: styleManaging && s !== '全部' }"
        @click="activeStyle = s"
      >
        {{ s }}
        <template v-if="styleManaging && s !== '全部' && !store.systemDhStyles.includes(s)">
          <span class="style-op" title="重命名分类" @click.stop="startRenameStyle(s)">
            <AppIcon name="edit" :size="11" />
          </span>
          <span class="style-op danger" title="删除分类" @click.stop="removeStyle(s)">
            <AppIcon name="trash" :size="11" />
          </span>
        </template>
      </button>
    </template>
    <span v-if="styleAdding" class="style-tab style-edit">
      <input
        :ref="autoFocus"
        v-model="styleNewName"
        class="style-edit-input"
        placeholder="新分类名称，回车确认"
        @keyup.enter="confirmAddStyle"
        @keyup.esc="cancelAddStyle"
        @blur="confirmAddStyle"
      />
    </span>
    <button v-else class="style-tab style-add" title="新增分类" @click="styleAdding = true">
      <AppIcon name="plus" :size="12" /> 分类
    </button>
    <button
      class="style-tab style-manage"
      :class="{ on: styleManaging }"
      @click="toggleStyleManaging"
    >
      <AppIcon :name="styleManaging ? 'check' : 'edit'" :size="12" />
      {{ styleManaging ? '完成' : '管理分类' }}
    </button>
  </div>
</template>

<style scoped>
/* 风格筛选 */
.style-tabs {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
  padding: 12px 22px 0;
}
.style-tab {
  border: 1px solid var(--border-dark);
  border-radius: var(--radius-lg);
  background: var(--palette-ffffff);
  color: var(--text);
  font-size: 13px;
  padding: 5px 14px;
  cursor: pointer;
  transition: all 0.15s;
}
.style-tab:hover {
  border-color: var(--primary);
  color: var(--primary);
}
.style-tab.active {
  border-color: var(--primary);
  background: var(--primary);
  color: var(--palette-ffffff);
}
.style-tab.managing {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
.style-op {
  display: inline-flex;
  align-items: center;
  opacity: 0.7;
  transition:
    opacity 0.15s,
    color 0.15s;
}
.style-op:hover {
  opacity: 1;
  color: var(--primary);
}
.style-op.danger:hover {
  color: var(--primary-active);
}
.style-tab.active .style-op:hover {
  color: var(--palette-ffffff);
}
.style-add,
.style-manage {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  border-style: dashed;
  color: var(--text-secondary);
}
.style-manage.on {
  border-style: solid;
  border-color: var(--primary);
  background: var(--primary-light);
  color: var(--primary);
}
.style-edit {
  display: inline-flex;
  padding: 0;
  border-color: var(--primary);
  background: var(--palette-ffffff);
}
.style-edit-input {
  width: 130px;
  border: none;
  outline: none;
  background: transparent;
  font-size: 13px;
  font-family: inherit;
  color: var(--text);
  padding: 5px 12px;
}
</style>
