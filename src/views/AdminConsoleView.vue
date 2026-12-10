<script setup lang="ts">
import { computed, onBeforeMount, ref } from 'vue'
import AdminModelComparisonPanel from '../components/AdminModelComparisonPanel.vue'
import AdminPromptOptimizerPanel from '../components/AdminPromptOptimizerPanel.vue'
import AdminPromptsPanel from '../components/AdminPromptsPanel.vue'
import AdminStoryboardOptionsPanel from '../components/AdminStoryboardOptionsPanel.vue'
import AdminServerMonitoringPanel from '../components/AdminServerMonitoringPanel.vue'
import AdminSideNav from '../components/AdminSideNav.vue'
import AdminSongEmotionProfilesPanel from '../components/AdminSongEmotionProfilesPanel.vue'
import AdminTopBar from '../components/AdminTopBar.vue'
import AdminImageBillingPanel from '../components/AdminImageBillingPanel.vue'
import AdminVideoBillingPanel from '../components/AdminVideoBillingPanel.vue'
import { useAuthStore } from '../stores/auth'
import type { AdminNavGroup, AdminNavItem } from '../types'
import AdminUsersPanel from '../components/admin-console/AdminUsersPanel.vue'
import AdminJobsPanel from '../components/admin-console/AdminJobsPanel.vue'
import AdminRecordsPanel from '../components/admin-console/AdminRecordsPanel.vue'
import AdminPerformancePanel from '../components/admin-console/AdminPerformancePanel.vue'
import AdminDashboardPanel from '../components/admin-console/AdminDashboardPanel.vue'
type Tab =
  | 'dashboard'
  | 'users'
  | 'projects'
  | 'jobs'
  | 'usage'
  | 'models'
  | 'errors'
  | 'audit'
  | 'llm'
  | 'requests'
  | 'perf'
  | 'server'
  | 'prompts'
  | 'categories'
  | 'song-emotions'
  | 'chat-comparison'
  | 'prompt-optimizer'
const auth = useAuthStore()
const tab = ref<Tab>(auth.user?.isSuperAdmin ? 'dashboard' : 'song-emotions')
/** 侧边导航分组（同类项合并为两级菜单）；新增页面时挂到对应组即可 */
const ALL_NAV_GROUPS: AdminNavGroup[] = [
  { key: 'overview', label: '总览', items: [{ key: 'dashboard', label: '仪表盘' }] },
  {
    key: 'business',
    label: '业务运营',
    items: [
      { key: 'projects', label: '项目' },
      { key: 'users', label: '用户' },
      { key: 'jobs', label: '生成任务' },
      { key: 'usage', label: '费用用量' },
    ],
  },
  {
    key: 'content',
    label: '内容配置',
    items: [
      { key: 'prompts', label: '提示词' },
      { key: 'categories', label: '通用分类' },
      { key: 'song-emotions', label: '歌曲情感库' },
      { key: 'models', label: '模型管理' },
    ],
  },
  {
    key: 'lab',
    label: '模型实验室',
    items: [
      { key: 'chat-comparison', label: 'Chat 模型对比' },
      { key: 'prompt-optimizer', label: '多参考提示词优化' },
    ],
  },
  {
    key: 'system',
    label: '系统监控',
    items: [
      { key: 'errors', label: '错误日志' },
      { key: 'audit', label: '操作审计' },
      { key: 'llm', label: 'LLM 调用' },
      { key: 'requests', label: '接口耗时' },
      { key: 'perf', label: '性能' },
      { key: 'server', label: '服务器监控' },
    ],
  },
]
const NAV_GROUPS = computed<AdminNavGroup[]>(() => {
  if (auth.user?.isSuperAdmin) return ALL_NAV_GROUPS
  const contentItems: AdminNavItem[] = []
  if (auth.user?.permissions?.includes('storyboard_options.read'))
    contentItems.push({ key: 'categories', label: '通用分类' })
  if (auth.user?.permissions?.includes('song_emotions.read'))
    contentItems.push({ key: 'song-emotions', label: '歌曲情感库' })
  if (contentItems.length)
    return [
      {
        key: 'content',
        label: '内容配置',
        items: contentItems,
      },
    ]
  return []
})
const activeTabStorageKey = computed(() => `admin-active-tab:${auth.user?.id || 'anonymous'}`)
const availableTabs = computed(
  () => new Set(NAV_GROUPS.value.flatMap((group) => group.items.map((item) => item.key))),
)
const restoreActiveTab = () => {
  try {
    const saved = localStorage.getItem(activeTabStorageKey.value)
    if (saved && availableTabs.value.has(saved)) {
      tab.value = saved as Tab
      return
    }
  } catch {
    // localStorage 不可用时保留角色对应的默认栏目。
  }
  if (!availableTabs.value.has(tab.value)) {
    const fallback = NAV_GROUPS.value[0]?.items[0]?.key
    if (fallback) tab.value = fallback as Tab
  }
}
const rememberActiveTab = (value: Tab) => {
  try {
    localStorage.setItem(activeTabStorageKey.value, value)
  } catch {
    // 隐私模式或存储空间不足不应阻断管理后台导航。
  }
}
const tabTitle = computed(
  () => NAV_GROUPS.value.flatMap((g) => g.items).find((i) => i.key === tab.value)?.label ?? '',
)
const groupTitle = computed(
  () => NAV_GROUPS.value.find((g) => g.items.some((i) => i.key === tab.value))?.label ?? '',
)
const activePanel = ref<{ loading: boolean } | null>(null)
const refresh = ref(0)
const select = (key: string) => {
  if (!availableTabs.value.has(key)) return
  tab.value = key as Tab
  rememberActiveTab(tab.value)
  refresh.value++
}
onBeforeMount(restoreActiveTab)
</script>

<template>
  <div class="console">
    <AdminSideNav :groups="NAV_GROUPS" :active="tab" @select="select" />
    <div class="admin-workspace">
      <AdminTopBar
        :group-title="groupTitle"
        :title="tabTitle"
        :loading="activePanel?.loading ?? false"
        @refresh="refresh++"
      />
      <main>
        <AdminDashboardPanel v-if="tab === 'dashboard'" ref="activePanel" :refresh="refresh" />
        <AdminUsersPanel v-else-if="tab === 'users'" ref="activePanel" :refresh="refresh" />
        <AdminJobsPanel v-else-if="tab === 'jobs'" ref="activePanel" :refresh="refresh" />
        <AdminPerformancePanel v-else-if="tab === 'perf'" ref="activePanel" :refresh="refresh" />
        <AdminRecordsPanel
          v-else-if="
            tab === 'projects' ||
            tab === 'models' ||
            tab === 'errors' ||
            tab === 'audit' ||
            tab === 'llm' ||
            tab === 'requests'
          "
          ref="activePanel"
          :key="tab"
          :tab="tab"
          :refresh="refresh"
        />
        <AdminPromptsPanel v-if="tab === 'prompts'" :reload-token="refresh" />
        <AdminStoryboardOptionsPanel v-if="tab === 'categories'" />
        <AdminSongEmotionProfilesPanel v-if="tab === 'song-emotions'" />
        <AdminModelComparisonPanel v-if="tab === 'chat-comparison'" />
        <AdminPromptOptimizerPanel v-if="tab === 'prompt-optimizer'" />
        <AdminServerMonitoringPanel v-if="tab === 'server'" />
        <AdminImageBillingPanel v-if="tab === 'usage'" />
        <AdminVideoBillingPanel v-if="tab === 'usage'" />
      </main>
    </div>
  </div>
</template>

<style scoped>
.console {
  --admin-bg: var(--palette-f5f7fa);
  --admin-surface: var(--palette-ffffff);
  --admin-border: var(--palette-e4e7ec);
  height: 100%;
  min-height: 0;
  background: var(--admin-bg);
  display: grid;
  grid-template-columns: 236px 1fr;
  color: var(--text);
  overflow: hidden;
}
.admin-workspace {
  display: flex;
  min-width: 0;
  min-height: 0;
  flex-direction: column;
  overflow: hidden;
}
main {
  min-width: 0;
  min-height: 0;
  flex: 1;
  overflow: auto;
  padding: 24px 30px 40px;
}
@media (max-width: 900px) {
  .console {
    grid-template-columns: 190px 1fr;
  }
  main {
    padding: 20px 18px 32px;
  }
}
@media (max-width: 640px) {
  .console {
    grid-template-columns: 1fr;
    grid-template-rows: auto minmax(0, 1fr);
  }
}
</style>
