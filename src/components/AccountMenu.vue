<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useLogout } from '../composables/useLogout'
import { useAuthStore } from '../stores/auth'
const auth = useAuthStore()
const { logout, loggingOut } = useLogout()
const menuOpen = ref(false)
const menu = ref<HTMLElement | null>(null)
const userName = computed(() => auth.user?.displayName || auth.user?.username || '用户')
const userInitial = computed(() => userName.value.trim().charAt(0).toUpperCase() || 'U')
const hasAdminAccess = computed(() => auth.canAccessAdmin)
const closeFromOutside = (event: MouseEvent) => {
  if (menu.value && !menu.value.contains(event.target as Node)) menuOpen.value = false
}
const closeFromEscape = (event: KeyboardEvent) => {
  if (event.key === 'Escape') menuOpen.value = false
}
onMounted(() => {
  document.addEventListener('click', closeFromOutside)
  document.addEventListener('keydown', closeFromEscape)
})
onBeforeUnmount(() => {
  document.removeEventListener('click', closeFromOutside)
  document.removeEventListener('keydown', closeFromEscape)
})
</script>

<template>
  <div ref="menu" class="user-menu">
    <button
      class="user-trigger"
      :aria-expanded="menuOpen"
      aria-haspopup="menu"
      @click.stop="menuOpen = !menuOpen"
    >
      <span class="user-name">{{ userName }}</span>
      <span class="user-avatar">{{ userInitial }}</span>
      <span class="chevron" :class="{ open: menuOpen }">⌄</span>
    </button>
    <div v-if="menuOpen" class="user-dropdown" role="menu">
      <div class="user-summary">
        <strong>{{ userName }}</strong
        ><span>@{{ auth.user?.username }}</span>
      </div>
      <RouterLink
        v-if="hasAdminAccess"
        role="menuitem"
        to="/admin"
        target="_blank"
        rel="noopener"
        @click="menuOpen = false"
        >管理后台</RouterLink
      >
      <RouterLink role="menuitem" to="/account/password" @click="menuOpen = false"
        >修改密码</RouterLink
      >
      <p v-if="auth.user?.mustChangePassword" class="password-warning">请尽快修改初始密码</p>
      <button class="logout" role="menuitem" :disabled="loggingOut" @click="logout">
        {{ loggingOut ? '正在退出登录…' : '退出登录' }}
      </button>
    </div>
  </div>
</template>

<style scoped>
.balance-pill,
.user-trigger {
  height: 38px;
  border: 1px solid var(--palette-ebded4);
  border-radius: var(--radius-md);
  background: var(--palette-rgba-255-255-255-0-92);
  box-shadow: inset 0 1px 0 var(--palette-ffffff);
  color: var(--palette-4d4239);
  cursor: pointer;
}
.balance-pill:hover,
.user-trigger:hover {
  border-color: var(--palette-f0b28f);
  background: var(--palette-ffffff);
}
.user-menu {
  position: relative;
}
.user-trigger {
  display: flex;
  align-items: center;
  gap: 7px;
  padding: 0 7px 0 12px;
  font: inherit;
}
.user-name {
  max-width: 100px;
  overflow: hidden;
  font-size: 13px;
  font-weight: 600;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.user-avatar {
  display: grid;
  width: 28px;
  height: 28px;
  place-items: center;
  border-radius: 50%;
  background: var(--primary-gradient);
  color: var(--palette-ffffff);
  font-size: var(--font-sm);
  font-weight: 700;
  box-shadow: 0 3px 9px var(--palette-rgba-255-94-36-0-18);
}
.chevron {
  margin-right: 2px;
  color: var(--palette-a08775);
  font-size: 13px;
  transition: transform 0.15s;
}
.chevron.open {
  transform: rotate(180deg);
}
.user-dropdown {
  position: absolute;
  top: 46px;
  right: 0;
  display: flex;
  width: 190px;
  flex-direction: column;
  padding: 8px;
  border: 1px solid var(--palette-eadfd6);
  border-radius: var(--radius-lg);
  background: var(--palette-ffffff);
  box-shadow: var(--shadow-dropdown);
}
.user-summary {
  display: flex;
  flex-direction: column;
  gap: 2px;
  margin: 0 4px 6px;
  padding: 7px 7px 10px;
  border-bottom: 1px solid var(--palette-f1e9e3);
}
.user-summary strong {
  font-size: 13px;
}
.user-summary span {
  color: var(--palette-a09186);
  font-size: 11px;
}
.user-dropdown a,
.logout {
  padding: 9px 11px;
  border: 0;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--palette-4a4038);
  text-align: left;
  text-decoration: none;
  font: inherit;
  font-size: 13px;
  cursor: pointer;
}
.user-dropdown a:hover,
.logout:hover {
  background: var(--primary-light);
  color: var(--primary);
}
.logout {
  color: var(--palette-d64b3f);
}
.password-warning {
  margin: 4px;
  padding: 7px 9px;
  border-radius: var(--radius-sm);
  background: var(--warning-light);
  color: var(--warning);
  font-size: 11px;
  line-height: 1.45;
}
@media (max-width: 640px) {
  .user-name {
    display: none;
  }
}
</style>
