<script setup lang="ts">
import { onMounted, ref } from 'vue'
import {
  createSongEmotion,
  deleteSongEmotion,
  importSongEmotions,
  listSongEmotions,
  updateSongEmotion,
  type SongEmotionInput,
  type SongEmotionProfile,
} from '../api/adminSongEmotions'
import { fetchGeneralStoryboardOptions } from '../api/domain'
import type { GeneralStoryboardOptions } from '../types'
import BaseModal from './base/BaseModal.vue'
import AdminPagination from './base/AdminPagination.vue'
import SongEmotionEditor from './SongEmotionEditor.vue'
import SongEmotionTable from './SongEmotionTable.vue'

const emptyForm = (): SongEmotionInput => ({
  songCode: '',
  songName: '',
  artists: '',
  lyrics: '',
  primaryCategory: null,
  secondaryCategory: null,
  tertiaryCategory: null,
  materialCategory: '',
  seasons: '',
  atmosphere: '',
  characterSetting: '',
  status: 2,
})
const items = ref<SongEmotionProfile[]>([])
const total = ref(0)
const page = ref(1)
const pageSize = 50
const keyword = ref('')
const loading = ref(false)
const busy = ref(false)
const error = ref('')
const notice = ref('')
const importInput = ref<HTMLInputElement | null>(null)
const open = ref(false)
const editing = ref(false)
const confirmingCode = ref('')
const form = ref<SongEmotionInput>(emptyForm())
const options = ref<GeneralStoryboardOptions | null>(null)

const load = async () => {
  loading.value = true
  error.value = ''
  try {
    const query = new URLSearchParams({
      limit: String(pageSize),
      offset: String((page.value - 1) * pageSize),
    })
    if (keyword.value.trim()) query.set('q', keyword.value.trim())
    const result = await listSongEmotions(query)
    items.value = result.items
    total.value = result.total
  } catch (e) {
    error.value = e instanceof Error ? e.message : '加载失败'
  } finally {
    loading.value = false
  }
}
const loadOptions = async () => {
  try {
    options.value = await fetchGeneralStoryboardOptions()
  } catch (e) {
    error.value = e instanceof Error ? e.message : '分类和季节选项加载失败'
  }
}
onMounted(() => {
  void load()
  void loadOptions()
})
const search = () => {
  page.value = 1
  void load()
}
const clearSearch = () => {
  keyword.value = ''
  page.value = 1
  void load()
}
const selectPage = (selected: number) => {
  page.value = selected
  void load()
}
const showCreate = () => {
  form.value = emptyForm()
  editing.value = false
  open.value = true
}
const chooseImport = () => importInput.value?.click()
const importXlsx = async (event: Event) => {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  if (!file) return
  busy.value = true
  error.value = ''
  notice.value = ''
  try {
    const result = await importSongEmotions(file)
    notice.value = `成功导入 ${result.imported} 条歌曲情感数据`
    page.value = 1
    await load()
  } catch (e) {
    error.value = e instanceof Error ? e.message : '导入失败'
  } finally {
    busy.value = false
    input.value = ''
  }
}
const showEdit = (item: SongEmotionProfile) => {
  form.value = { ...item }
  editing.value = true
  open.value = true
  confirmingCode.value = ''
}
const close = () => {
  if (!busy.value) open.value = false
}
const save = async () => {
  if (!/^\d{5,}$/.test(form.value.songCode) || !form.value.songName.trim()) {
    error.value = '歌曲编号至少 5 位数字，歌名不能为空'
    return
  }
  busy.value = true
  error.value = ''
  try {
    if (!form.value.materialCategory.trim())
      form.value.materialCategory = [
        form.value.primaryCategory,
        form.value.secondaryCategory,
        form.value.tertiaryCategory,
      ]
        .filter(Boolean)
        .join('-')
    if (editing.value) await updateSongEmotion(form.value)
    else await createSongEmotion(form.value)
    open.value = false
    await load()
  } catch (e) {
    error.value = e instanceof Error ? e.message : '保存失败'
  } finally {
    busy.value = false
  }
}
const remove = async (songCode: string) => {
  busy.value = true
  error.value = ''
  try {
    await deleteSongEmotion(songCode)
    confirmingCode.value = ''
    await load()
  } catch (e) {
    error.value = e instanceof Error ? e.message : '删除失败'
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <div class="panel">
    <div class="toolbar">
      <form class="search" @submit.prevent="search">
        <div class="search-input">
          <input v-model="keyword" placeholder="搜索编号、歌名或歌手" aria-label="搜索歌曲情感库" />
          <button
            v-if="keyword"
            class="clear-search"
            type="button"
            aria-label="清空搜索"
            title="清空搜索"
            @click="clearSearch"
          >
            ×
          </button>
        </div>
        <button type="submit">查询</button>
      </form>
      <div class="toolbar-actions">
        <input
          ref="importInput"
          class="file-input"
          type="file"
          accept=".xlsx,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
          aria-label="选择歌曲情感库 XLSX 文件"
          @change="importXlsx"
        />
        <button type="button" :disabled="busy" @click="chooseImport">
          {{ busy ? '处理中…' : '导入 XLSX' }}
        </button>
        <button class="primary" type="button" @click="showCreate">新增歌曲</button>
      </div>
    </div>
    <div class="list-meta">
      <span>歌曲情感数据</span>
      <AdminPagination
        :page="page"
        :total="total"
        :page-size="pageSize"
        position="顶部"
        @change="selectPage"
      />
    </div>
    <p v-if="error" class="error">{{ error }}</p>
    <p v-if="notice" class="notice">{{ notice }}</p>
    <p v-if="loading">加载中…</p>
    <SongEmotionTable
      v-else
      v-model:confirmation="confirmingCode"
      :items="items"
      :busy="busy"
      @edit="showEdit"
      @remove="remove"
    />
    <AdminPagination
      :page="page"
      :total="total"
      :page-size="pageSize"
      position="底部"
      @change="selectPage"
    />
    <BaseModal
      :open="open"
      :loading="busy"
      :title="editing ? '编辑歌曲情感' : '新增歌曲情感'"
      width="760px"
      @close="close"
    >
      <SongEmotionEditor
        v-model="form"
        :editing="editing"
        :busy="busy"
        :options="options"
        @submit="save"
        @cancel="close"
      />
    </BaseModal>
  </div>
</template>

<style scoped src="./AdminSongEmotionProfilesPanel.css"></style>
