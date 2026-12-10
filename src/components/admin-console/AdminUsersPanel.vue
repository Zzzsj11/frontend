<script setup lang="ts">
import { computed, ref } from 'vue'
import { apiRequest } from '../../api/client'
import type { AdminRow } from './records'
import BaseSelect from '../base/BaseSelect.vue'
import AdminRecordTable from './AdminRecordTable.vue'
import { useAdminList } from './useAdminList'
const props = defineProps<{ refresh: number }>()
const searchInput = ref('')
const keyword = ref('')
const cursors = ref([''])
const { data, error, notice, loading, rows, load } = useAdminList(
  () => {
    const query = new URLSearchParams({ paged: 'true', limit: '50' })
    if (keyword.value) query.set('q', keyword.value)
    const after = cursors.value[cursors.value.length - 1]
    if (after) query.set('cursor', after)
    return `/admin/users?${query}`
  },
  () => props.refresh,
)
const nextCursor = computed(() => (Array.isArray(data.value) ? null : data.value?.nextCursor))
const search = () => {
  keyword.value = searchInput.value.trim()
  cursors.value = ['']
  void load()
}
const nextPage = () => {
  if (!nextCursor.value) return
  cursors.value.push(nextCursor.value)
  void load()
}
const previousPage = () => {
  if (cursors.value.length <= 1) return
  cursors.value.pop()
  void load()
}
/** 用户 tab：创建用户表单 + 启用/禁用操作（原独立用户管理页合并至此） */
const userForm = ref({
  username: '',
  displayName: '',
  password: '',
  dailyChatLimit: 1000,
  dailyImageLimit: 1000,
  dailyVideoLimit: 1000,
})
const createUser = async () => {
  error.value = ''
  notice.value = ''
  try {
    await apiRequest('/admin/users', {
      method: 'POST',
      body: JSON.stringify({
        username: userForm.value.username,
        password: userForm.value.password,
        display_name: userForm.value.displayName,
        role: 'user',
        daily_chat_limit: userForm.value.dailyChatLimit,
        daily_image_limit: userForm.value.dailyImageLimit,
        daily_video_limit: userForm.value.dailyVideoLimit,
      }),
    })
    userForm.value = {
      username: '',
      displayName: '',
      password: '',
      dailyChatLimit: 1000,
      dailyImageLimit: 1000,
      dailyVideoLimit: 1000,
    }
    notice.value = '用户创建成功，首次登录需修改初始密码'
    await load()
  } catch (e) {
    error.value = e instanceof Error ? e.message : '创建失败'
  }
}
const saveUserDailyLimits = async (row: AdminRow) => {
  error.value = ''
  notice.value = ''
  try {
    await apiRequest(`/admin/users/${row.id}`, {
      method: 'PATCH',
      body: JSON.stringify({
        daily_chat_limit: row.dailyChatLimit,
        daily_image_limit: row.dailyImageLimit,
        daily_video_limit: row.dailyVideoLimit,
      }),
    })
    notice.value = `已保存 ${row.username || '用户'} 的每日调用上限`
    await load()
  } catch (e) {
    error.value = e instanceof Error ? e.message : '保存每日调用上限失败'
  }
}
const toggleUser = async (row: AdminRow) => {
  error.value = ''
  try {
    await apiRequest(`/admin/users/${row.id}`, {
      method: 'PATCH',
      body: JSON.stringify({ status: row.status === 'active' ? 'disabled' : 'active' }),
    })
    await load()
  } catch (e) {
    error.value = e instanceof Error ? e.message : '操作失败'
  }
}
const adminRoleCode = (row: AdminRow) =>
  row.adminRoleCodes?.includes('super_admin')
    ? 'super_admin'
    : row.adminRoleCodes?.includes('ass_admin')
      ? 'ass_admin'
      : 'none'
const saveAdminRole = async (row: AdminRow, event: Event) => {
  const adminRoleCode = (event.target as HTMLSelectElement).value
  error.value = ''
  try {
    await apiRequest(`/admin/users/${row.id}/admin-role`, {
      method: 'PUT',
      body: JSON.stringify({ admin_role_code: adminRoleCode }),
    })
    notice.value = `已更新 ${row.username || '用户'} 的后台角色`
    await load()
  } catch (e) {
    error.value = e instanceof Error ? e.message : '后台角色更新失败'
    await load()
  }
}
defineExpose({ loading })
</script>

<template>
  <p v-if="error" class="error">{{ error }}</p>
  <p v-if="notice" class="notice">{{ notice }}</p>
  <p v-if="loading">加载中…</p>
  <form class="filters" @submit.prevent="createUser">
    <input v-model="userForm.username" placeholder="用户名" required minlength="3" />
    <input v-model="userForm.displayName" placeholder="显示名称" />
    <input
      v-model="userForm.password"
      type="password"
      placeholder="初始密码（至少 8 位）"
      required
      minlength="8"
    />
    <label class="quota-field"
      >Chat/日<input v-model.number="userForm.dailyChatLimit" type="number" min="1"
    /></label>
    <label class="quota-field"
      >图片/日<input v-model.number="userForm.dailyImageLimit" type="number" min="1"
    /></label>
    <label class="quota-field"
      >视频/日<input v-model.number="userForm.dailyVideoLimit" type="number" min="1"
    /></label>
    <button class="refresh" type="submit">创建用户</button>
  </form>
  <form class="filters" @submit.prevent="search">
    <input
      v-model="searchInput"
      type="search"
      aria-label="搜索用户"
      placeholder="搜索用户名或显示名称"
    />
    <button class="refresh" type="submit">搜索</button>
  </form>
  <AdminRecordTable :rows="rows"
    ><template #actions="{ row }">
      <label class="admin-role-editor"
        >后台角色
        <BaseSelect :value="adminRoleCode(row)" @change="saveAdminRole(row, $event)">
          <option value="none">普通用户</option>
          <option value="ass_admin">内容配置管理员</option>
          <option value="super_admin">超级管理员</option>
        </BaseSelect>
      </label>
      <div class="user-quota-editor">
        <label>Chat/日<input v-model.number="row.dailyChatLimit" type="number" min="1" /></label>
        <label>图片/日<input v-model.number="row.dailyImageLimit" type="number" min="1" /></label>
        <label>视频/日<input v-model.number="row.dailyVideoLimit" type="number" min="1" /></label>
        <button class="action" @click="saveUserDailyLimits(row)">保存日限额</button>
      </div>
      <button class="action" @click="toggleUser(row)">
        {{ row.status === 'active' ? '禁用' : '启用' }}
      </button>
    </template></AdminRecordTable
  >
  <nav class="filters" aria-label="用户列表分页">
    <button class="refresh" :disabled="loading || cursors.length <= 1" @click="previousPage">
      上一页
    </button>
    <span>第 {{ cursors.length }} 页</span>
    <button class="refresh" :disabled="loading || !!error || !nextCursor" @click="nextPage">
      下一页
    </button>
  </nav>
</template>

<style scoped src="./adminLists.css"></style>
