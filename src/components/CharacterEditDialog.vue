<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useProjectStore } from '../stores/project'
import AppIcon from './AppIcon.vue'
import ImageModelSelect from './ImageModelSelect.vue'
import { DEFAULT_IMAGE_MODEL } from '../generationModels'
import BaseModal from './base/BaseModal.vue'
import CharacterZoom from './CharacterZoom.vue'
import { confirmDialog } from '../composables/useConfirmDialog'
import type { DigitalHuman } from '../types'
defineProps<{ filtered: DigitalHuman[] }>()
const emit = defineEmits<{ preview: [human: DigitalHuman] }>()
const store = useProjectStore()
const editId = defineModel<string | null>({ required: true })
const editing = computed(() => store.digitalHumans.find((d) => d.id === editId.value))
const editName = ref('')
const editStyle = ref('')
const editDesc = ref('')
const editError = ref('')
const regenBusy = computed(() => !!editing.value && store.dhRegeneratingId === editing.value.id)
watch(
  editId,
  (id) => {
    const dh = store.digitalHumans.find((d) => d.id === id)
    if (!dh) return
    editName.value = dh.name
    editStyle.value = dh.style
    editDesc.value = dh.description
    editError.value = ''
  },
  { immediate: true },
)

const closeEdit = () => {
  if (regenBusy.value) return
  editId.value = null
}

/** 把表单草稿写回 store，并同步保存到后端 */
const applyEdit = async () => {
  if (!editing.value) return
  await store.updateDigitalHuman(editing.value.id, {
    name: editName.value.trim() || editing.value.name,
    style: editStyle.value.trim() || '自定义',
    description: editDesc.value.trim() || editing.value.description,
  })
}

const saveEdit = async () => {
  try {
    await applyEdit()
    editId.value = null
  } catch {
    editError.value = '名称保存失败，请重试'
  }
}

/** 用当前提示词重新生成形象，成功后图片本地化存储并替换头像（会覆盖当前形象，需二次确认） */
const regenAvatar = async () => {
  if (!editing.value || regenBusy.value) return
  if (
    !(await confirmDialog({
      title: '重新生成数字人形象',
      message: `确定重新生成「${editing.value.name}」的形象？当前形象将被覆盖。`,
      confirmText: '重新生成',
    }))
  )
    return
  editError.value = ''
  try {
    await applyEdit()
    await store.regenerateDigitalHumanAvatar(editing.value.id)
  } catch (e) {
    editError.value = e instanceof Error ? e.message : '生成失败，请稍后重试'
  }
}

const removeDh = async () => {
  if (!editing.value || regenBusy.value) return
  if (
    !(await confirmDialog({
      title: '删除数字人',
      message: `确定删除数字人「${editing.value.name}」？将同时从角色阵容与所有视频中移除。`,
      confirmText: '删除',
      danger: true,
    }))
  )
    return
  try {
    await store.deleteDigitalHuman(editing.value.id)
    editId.value = null
  } catch (error) {
    editError.value = error instanceof Error ? error.message : '删除失败，请重试'
  }
}
</script>

<template>
  <BaseModal
    :open="!!editing"
    level="nested"
    width="640px"
    max-height="90vh"
    :aria-label="`编辑数字人 · ${editing?.name ?? ''}`"
    @close="closeEdit"
  >
    <template #title>
      <AppIcon name="edit" :size="15" /> 编辑数字人 · {{ editing?.name }}
    </template>
    <template v-if="editing">
      <div class="edit-body">
        <div class="edit-portrait" title="点击查看大图" @click="emit('preview', editing)">
          <img :src="editing.originalAvatar || editing.avatar" :alt="editing.name" />
          <CharacterZoom :human="editing" :humans="filtered" :edit-label="(id) => (editId = id)" />
          <div v-if="regenBusy" class="edit-regen-mask">
            <span class="spinner light" />
            正在重新生成形象…
          </div>
        </div>
        <div class="edit-form">
          <div class="edit-row">
            <div class="edit-col">
              <label class="edit-label">名称</label>
              <input v-model="editName" class="gen-input" :disabled="editing.readOnly" />
            </div>
            <div class="edit-col">
              <label class="edit-label">风格</label>
              <input
                v-model="editStyle"
                class="gen-input"
                list="dh-style-options"
                :disabled="editing.readOnly"
              />
            </div>
          </div>
          <ImageModelSelect
            v-if="!editing.readOnly"
            :model-value="DEFAULT_IMAGE_MODEL"
            label="人物图片模型"
            :disabled="regenBusy"
          />
          <label class="edit-label">身份特征（不含服装、年代或职业）</label>
          <textarea v-model="editDesc" class="gen-desc" rows="2" :disabled="editing.readOnly" />
          <span class="readonly-tip"
            >重新生成的形象为中性灰背景、白色圆领 T
            恤的单人正面大头照；视频造型由歌曲曲风与当前分镜决定。</span
          >
          <span v-if="editing.readOnly" class="readonly-tip"
            >系统人物为全局只读资产，所有用户均可使用，但不能编辑、重新生成或删除。</span
          >
          <span v-if="editError" class="gen-error">{{ editError }}</span>
        </div>
      </div>
    </template>
    <template v-if="editing" #footer>
      <button v-if="!editing.readOnly" class="edit-delete" :disabled="regenBusy" @click="removeDh">
        <AppIcon name="trash" :size="13" /> 删除数字人
      </button>
      <div class="edit-foot-right">
        <button
          class="edit-cast"
          :class="{ in: store.castIds.includes(editing.id) }"
          :disabled="store.castSaving"
          @click="store.toggleCast(editing.id)"
        >
          <AppIcon :name="store.castIds.includes(editing.id) ? 'check' : 'users'" :size="13" />
          {{ store.castIds.includes(editing.id) ? '已在阵容 · 点击移出' : '加入当前阵容' }}
        </button>
        <button
          v-if="!editing.readOnly"
          class="edit-regen"
          :disabled="regenBusy"
          @click="regenAvatar"
        >
          <span v-if="regenBusy" class="spinner" />
          <AppIcon v-else name="sparkles" :size="13" />
          {{ regenBusy ? '正在生成大头照…' : '重新生成大头照' }}
        </button>
        <button v-if="!editing.readOnly" class="edit-save" :disabled="regenBusy" @click="saveEdit">
          保存
        </button>
        <button v-else class="edit-save" @click="closeEdit">关闭</button>
      </div>
    </template>
  </BaseModal>
</template>

<style scoped src="./CharacterEditDialog.css"></style>
