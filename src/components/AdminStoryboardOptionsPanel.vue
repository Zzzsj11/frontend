<script setup lang="ts">
import BaseSelect from './base/BaseSelect.vue'
import { computed, onMounted, ref, watch } from 'vue'
import {
  deleteStoryboardOption,
  listStoryboardOptions,
  updateStoryboardOption,
  type StoryboardOptionItem,
  type StoryboardOptionKind,
} from '../api/adminStoryboardOptions'
import AppIcon from './AppIcon.vue'

import StoryboardOptionCreateForm from './StoryboardOptionCreateForm.vue'
import { useStoryboardOptionTree } from '../composables/useStoryboardOptionTree'
const kinds: [StoryboardOptionKind, string][] = [
  ['genre', '曲风分类'],
  ['season', '季节'],
  ['age_group', '年龄段'],
  ['visual_style', '画面风格'],
]

const kind = ref<StoryboardOptionKind>('genre')
const items = ref<StoryboardOptionItem[]>([])
const loading = ref(false)
const error = ref('')
/** 操作进行中（防重复提交） */
const busy = ref(false)

const kindLabel = computed(() => kinds.find(([value]) => value === kind.value)?.[1] ?? '')

const load = async () => {
  loading.value = true
  error.value = ''
  try {
    items.value = [...(await listStoryboardOptions(kind.value))]
  } catch (e) {
    error.value = e instanceof Error ? e.message : '加载失败'
  } finally {
    loading.value = false
  }
}
watch(kind, () => {
  cancelEdit()
  cancelAdd()
  confirmingId.value = ''
  void load()
})
onMounted(load)

const { rows, moveItem, isFirst, isLast } = useStoryboardOptionTree(items, busy, error)
// ---------- 重命名（行内编辑） ----------
const editingId = ref('')
const editingName = ref('')
const startEdit = (item: StoryboardOptionItem) => {
  cancelAdd()
  confirmingId.value = ''
  editingId.value = item.id
  editingName.value = item.name
}
const cancelEdit = () => {
  editingId.value = ''
  editingName.value = ''
}
const submitEdit = async (item: StoryboardOptionItem) => {
  const name = editingName.value.trim()
  if (!name || name === item.name) return cancelEdit()
  busy.value = true
  error.value = ''
  try {
    await updateStoryboardOption(item.id, { name })
    cancelEdit()
    await load()
  } catch (e) {
    error.value = e instanceof Error ? e.message : '保存失败'
  } finally {
    busy.value = false
  }
}

// ---------- 新增（行内表单；addingUnder: null=根级，string=父节点 id） ----------
const addingUnder = ref<string | null | undefined>(undefined)
const startAdd = (parentId: string | null) => {
  cancelEdit()
  confirmingId.value = ''
  addingUnder.value = parentId
}
const cancelAdd = () => {
  addingUnder.value = undefined
}
const optionAdded = (created: StoryboardOptionItem) => {
  if (created.kind === kind.value) items.value.push(created)
  cancelAdd()
}
// ---------- 删除（二次确认；genre 级联子孙由后端处理） ----------
const confirmingId = ref('')
const removeItem = async (item: StoryboardOptionItem) => {
  busy.value = true
  error.value = ''
  try {
    await deleteStoryboardOption(item.id)
    confirmingId.value = ''
    await load()
  } catch (e) {
    error.value = e instanceof Error ? e.message : '删除失败'
  } finally {
    busy.value = false
  }
}
const updateCastPolicy = async (item: StoryboardOptionItem, event: Event) => {
  const value = (event.target as HTMLSelectElement).value
  busy.value = true
  error.value = ''
  try {
    await updateStoryboardOption(item.id, {
      castPolicy: value ? (value as 'required' | 'optional_random') : null,
    })
    await load()
  } catch (e) {
    error.value = e instanceof Error ? e.message : '人物策略保存失败'
  } finally {
    busy.value = false
  }
}
/** 新增位置标签：根级或具体父分类名 */
const addingUnderName = computed(() => {
  if (addingUnder.value === undefined) return ''
  if (addingUnder.value === null) return kindLabel.value
  return items.value.find((x) => x.id === addingUnder.value)?.name ?? ''
})
</script>

<template>
  <div class="options-panel">
    <div class="kind-tabs">
      <button
        v-for="[value, label] in kinds"
        :key="value"
        class="kind-tab"
        :class="{ on: kind === value }"
        @click="kind = value"
      >
        {{ label }}
      </button>
      <button class="add-root" :disabled="busy" @click="startAdd(null)">
        <AppIcon name="plus" :size="14" /> 新增{{ kindLabel }}
      </button>
    </div>

    <p v-if="error" class="error">{{ error }}</p>

    <!-- 行内新增表单 -->
    <StoryboardOptionCreateForm
      v-if="addingUnder === null"
      v-model:busy="busy"
      :parent-id="addingUnder"
      :parent-name="addingUnderName"
      :kind="kind"
      :kind-label="kindLabel"
      @saved="optionAdded"
      @error="error = $event"
      @cancel="cancelAdd"
    />
    <p v-if="loading" class="muted">加载中…</p>
    <table v-else class="options-table">
      <thead>
        <tr>
          <th>名称</th>
          <th v-if="kind === 'genre'">人物选择策略</th>
          <th class="ops-col">操作</th>
        </tr>
      </thead>
      <tbody>
        <template v-for="row in rows" :key="row.item.id">
          <tr>
            <td>
              <span class="name-cell" :style="{ paddingLeft: `${row.depth * 22}px` }">
                <span v-if="row.depth > 0" class="depth-mark">└</span>
                <template v-if="editingId === row.item.id">
                  <input
                    v-model="editingName"
                    class="name-input"
                    maxlength="60"
                    @keyup.enter="submitEdit(row.item)"
                    @keyup.esc="cancelEdit"
                  />
                  <button class="op-btn primary" :disabled="busy" @click="submitEdit(row.item)">
                    <AppIcon name="check" :size="13" />
                  </button>
                  <button class="op-btn" :disabled="busy" @click="cancelEdit">
                    <AppIcon name="close" :size="13" />
                  </button>
                </template>
                <template v-else>{{ row.item.name }}</template>
              </span>
            </td>
            <td v-if="kind === 'genre'">
              <BaseSelect
                class="policy-select"
                :value="row.item.castPolicy ?? ''"
                :disabled="busy"
                :aria-label="`${row.item.name}人物选择策略`"
                @change="updateCastPolicy(row.item, $event)"
              >
                <option value="">继承上级（默认自动匹配）</option>
                <option value="required">必须手动选择</option>
                <option value="optional_random">可选，未选自动匹配</option>
              </BaseSelect>
            </td>
            <td class="ops-col">
              <template v-if="confirmingId === row.item.id">
                <span class="danger-text"
                  >确认删除{{ row.depth < 2 && kind === 'genre' ? '（含子级）' : '' }}？</span
                >
                <button class="op-btn danger" :disabled="busy" @click="removeItem(row.item)">
                  确认
                </button>
                <button class="op-btn" :disabled="busy" @click="confirmingId = ''">取消</button>
              </template>
              <template v-else>
                <button class="op-btn" title="重命名" :disabled="busy" @click="startEdit(row.item)">
                  <AppIcon name="edit" :size="13" />
                </button>
                <button
                  v-if="kind === 'genre' && row.depth < 2"
                  class="op-btn"
                  title="新增子级"
                  :disabled="busy"
                  @click="startAdd(row.item.id)"
                >
                  <AppIcon name="plus" :size="13" />
                </button>
                <button
                  class="op-btn text"
                  :disabled="busy || isFirst(row.item)"
                  @click="moveItem(row.item, -1)"
                >
                  上移
                </button>
                <button
                  class="op-btn text"
                  :disabled="busy || isLast(row.item)"
                  @click="moveItem(row.item, 1)"
                >
                  下移
                </button>
                <button
                  class="op-btn"
                  title="删除"
                  :disabled="busy"
                  @click="confirmingId = row.item.id"
                >
                  <AppIcon name="trash" :size="13" />
                </button>
              </template>
            </td>
          </tr>
          <tr v-if="addingUnder === row.item.id" class="inline-add-row">
            <td :colspan="kind === 'genre' ? 3 : 2">
              <StoryboardOptionCreateForm
                v-model:busy="busy"
                :parent-id="row.item.id"
                :parent-name="addingUnderName"
                :kind="kind"
                :kind-label="kindLabel"
                @saved="optionAdded"
                @error="error = $event"
                @cancel="cancelAdd"
              />
            </td>
          </tr>
        </template>
        <tr v-if="!rows.length">
          <td :colspan="kind === 'genre' ? 3 : 2" class="muted">
            暂无选项，点击右上角「新增{{ kindLabel }}」
          </td>
        </tr>
      </tbody>
    </table>
    <p class="hint">已生成项目保存的是分类中文名，此处增删改不影响历史项目。</p>
  </div>
</template>

<style scoped src="./AdminStoryboardOptionsPanel.css"></style>
