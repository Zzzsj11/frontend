import { computed, type Ref } from 'vue'
import { reorderStoryboardOptions, type StoryboardOptionItem } from '../api/adminStoryboardOptions'
export function useStoryboardOptionTree(
  items: Ref<StoryboardOptionItem[]>,
  busy: Ref<boolean>,
  error: Ref<string>,
) {
  /** 展示行：genre 按 parentId 组树后深度优先拍平（带 depth 缩进）；其他 kind 同级平铺 */
  interface OptionRow {
    item: StoryboardOptionItem
    depth: number
  }
  const rows = computed<OptionRow[]>(() => {
    const byParent = new Map<string | null, StoryboardOptionItem[]>()
    for (const item of items.value) {
      const list = byParent.get(item.parentId) ?? []
      list.push(item)
      byParent.set(item.parentId, list)
    }
    for (const list of byParent.values()) list.sort((a, b) => a.sortOrder - b.sortOrder)
    const out: OptionRow[] = []
    const walk = (parentId: string | null, depth: number) => {
      for (const item of byParent.get(parentId) ?? []) {
        out.push({ item, depth })
        walk(item.id, depth + 1)
      }
    }
    walk(null, 0)
    return out
  })

  /** 同级兄弟（排序后），用于上移/下移 */
  const siblingsOf = (item: StoryboardOptionItem) =>
    rows.value.filter((row) => row.item.parentId === item.parentId).map((row) => row.item)
  // ---------- 排序：本地即时换位，后端一次性原子保存完整同级顺序 ----------
  const moveItem = async (item: StoryboardOptionItem, delta: -1 | 1) => {
    const siblings = siblingsOf(item)
    const index = siblings.findIndex((x) => x.id === item.id)
    const other = siblings[index + delta]
    if (!other || busy.value) return
    const previous = items.value.map((entry) => ({ ...entry }))
    const orderedIds = siblings.map((entry) => entry.id)
    ;[orderedIds[index], orderedIds[index + delta]] = [orderedIds[index + delta], orderedIds[index]]
    const sortOrderById = new Map(orderedIds.map((id, sortOrder) => [id, sortOrder]))
    items.value = items.value.map((entry) => {
      const sortOrder = sortOrderById.get(entry.id)
      return sortOrder === undefined ? entry : { ...entry, sortOrder }
    })
    busy.value = true
    error.value = ''
    try {
      const result = await reorderStoryboardOptions(orderedIds)
      const savedById = new Map(result.items.map((entry) => [entry.id, entry]))
      items.value = items.value.map((entry) => savedById.get(entry.id) ?? entry)
    } catch (e) {
      items.value = previous
      error.value = e instanceof Error ? e.message : '排序失败'
    } finally {
      busy.value = false
    }
  }
  const isFirst = (item: StoryboardOptionItem) => siblingsOf(item)[0]?.id === item.id
  const isLast = (item: StoryboardOptionItem) => siblingsOf(item).at(-1)?.id === item.id
  return { rows, moveItem, isFirst, isLast }
}
