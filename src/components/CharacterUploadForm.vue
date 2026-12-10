<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useProjectStore } from '../stores/project'
import AppIcon from './AppIcon.vue'
import ImageModelSelect from './ImageModelSelect.vue'
import { DEFAULT_IMAGE_MODEL } from '../generationModels'
import ImageZoom from './ImageZoom.vue'
const emit = defineEmits<{ added: [] }>()
const store = useProjectStore()
// 上传自定义数字人：自备头像 + 名称/风格（名称、风格为必填，头像/描述可选）
const uploadOpen = defineModel<boolean>({ required: true })
const upName = ref('')
const upStyle = ref('')
const upDesc = ref('')
const upAvatar = ref('')
const upAvatarLoading = ref(false)
const upAvatarError = ref('')
const upFileRef = ref<HTMLInputElement>()
const uploadError = ref('')
watch(uploadOpen, (open) => {
  if (open) uploadError.value = ''
})
const canUpload = computed(
  () =>
    !!upName.value.trim() &&
    !!upStyle.value.trim() &&
    !upAvatarLoading.value &&
    !upAvatarError.value,
)

const onUpAvatarChange = (e: Event) => {
  const target = e.target as HTMLInputElement
  const file = target.files?.[0]
  target.value = ''
  if (!file || upAvatarLoading.value || store.dhGenerating) return
  // 新选择失败时不能再使用旧图，也不能静默退回无参考图生成。
  upAvatar.value = ''
  uploadError.value = ''
  if (!file.type.startsWith('image/')) {
    upAvatarError.value = '请选择图片文件'
    return
  }
  upAvatarLoading.value = true
  const url = URL.createObjectURL(file)
  const img = new Image()
  img.onload = () => {
    try {
      if (!img.width || !img.height) throw new Error('无效图片尺寸')
      const ratio = Math.min(1024 / img.width, 1536 / img.height, 1)
      const canvas = document.createElement('canvas')
      canvas.width = Math.max(1, Math.round(img.width * ratio))
      canvas.height = Math.max(1, Math.round(img.height * ratio))
      const context = canvas.getContext('2d')
      if (!context) throw new Error('无法读取图片')
      context.drawImage(img, 0, 0, canvas.width, canvas.height)
      upAvatar.value = canvas.toDataURL('image/jpeg', 0.9)
      upAvatarError.value = ''
    } catch {
      upAvatarError.value = '图片无法读取，请重新选择'
    } finally {
      upAvatarLoading.value = false
      URL.revokeObjectURL(url)
    }
  }
  img.onerror = () => {
    upAvatarLoading.value = false
    upAvatarError.value = '图片无法读取，请重新选择'
    URL.revokeObjectURL(url)
  }
  img.src = url
}

const removeUpAvatar = () => {
  if (upAvatarLoading.value || store.dhGenerating) return
  upAvatar.value = ''
  upAvatarError.value = ''
}

const submitUpload = async () => {
  if (upAvatarError.value || !canUpload.value || store.dhGenerating) return
  const name = upName.value.trim()
  const style = upStyle.value.trim()
  uploadError.value = ''
  try {
    await store.addCustomDigitalHuman({
      name,
      style,
      description: upDesc.value.trim(),
      avatar: upAvatar.value || undefined,
    })
    // 生成完成后才清空
    uploadOpen.value = false
    upName.value = ''
    upStyle.value = ''
    upDesc.value = ''
    upAvatar.value = ''
    emit('added')
  } catch (error) {
    uploadError.value = error instanceof Error ? error.message : '数字人上传失败，请稍后重试'
  }
}
</script>

<template>
  <div v-show="uploadOpen" class="gen-panel upload-panel">
    <div class="upload-body">
      <div
        class="upload-avatar"
        :class="{ filled: upAvatar, disabled: store.dhGenerating }"
        :title="
          store.dhGenerating ? '正在生成中，请稍候' : '点击上传人物参考图（将统一生成大头照）'
        "
        @click="!store.dhGenerating && upFileRef?.click()"
      >
        <template v-if="upAvatar"
          ><img :src="upAvatar" alt="头像预览" /><ImageZoom :src="upAvatar" alt="上传的人物参考图"
        /></template>
        <template v-else>
          <AppIcon name="image" :size="24" />
          <span>上传人物参考图<br />（推荐）</span>
        </template>
      </div>
      <input ref="upFileRef" type="file" accept="image/*" hidden @change="onUpAvatarChange" />
      <div class="upload-fields">
        <ImageModelSelect
          :model-value="DEFAULT_IMAGE_MODEL"
          label="人物图片模型"
          :disabled="store.dhGenerating"
        />
        <div class="gen-row">
          <input
            v-model="upName"
            class="gen-input gen-name"
            placeholder="人物名称（必填）"
            :disabled="store.dhGenerating"
          />
          <input
            v-model="upStyle"
            class="gen-input gen-style"
            list="dh-style-options"
            placeholder="风格分类（必填）"
            :disabled="store.dhGenerating"
          />
        </div>
        <textarea
          v-model="upDesc"
          class="gen-desc"
          rows="2"
          placeholder="身份特征（可选，仅填写五官、年龄感、发型等；不要填写服装）"
          :disabled="store.dhGenerating"
        />
      </div>
    </div>
    <div class="gen-actions">
      <span class="upload-tip"
        >参考图会先存入素材库，再生成一张白T灰底的正面大头照（1024×1536）；未上传时按身份特征生成</span
      >
      <button
        v-if="upAvatar || upAvatarError"
        class="btn-outline"
        :disabled="upAvatarLoading || store.dhGenerating"
        @click="removeUpAvatar"
      >
        移除参考图
      </button>
      <button class="gen-submit" :disabled="!canUpload || store.dhGenerating" @click="submitUpload">
        <span v-if="store.dhGenerating" class="spinner light" />
        <AppIcon v-else name="check" :size="14" />
        {{
          store.dhGenerating
            ? store.dhGeneratingPhase === 'uploading'
              ? '正在上传…'
              : '正在生成大头照…'
            : '添加到资产库'
        }}
      </button>
    </div>
    <p v-if="upAvatarError" class="error-tip" role="alert">{{ upAvatarError }}</p>
    <p v-if="uploadError" class="error-tip" role="alert">{{ uploadError }}</p>
  </div>
</template>

<style scoped src="./CharacterUploadForm.css"></style>
