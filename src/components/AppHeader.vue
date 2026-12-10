<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted } from 'vue'
import { useAuthStore } from '../stores/auth'
import { formatChinaDateTime } from '../utils/dateTime'
import DeploymentBadge from './DeploymentBadge.vue'
import AccountMenu from './AccountMenu.vue'
const auth = useAuthStore()
const allInOneTitle = computed(() => {
  const credits = auth.allInOneCredits
  if (!credits?.available)
    return credits?.message?.replace(/all in one/gi, '平台') || '点击刷新平台积分'
  if (!auth.user?.isSuperAdmin)
    return `更新于 ${formatChinaDateTime(credits.updatedAt ?? '')} · 点击刷新平台积分`
  return `当前 Key ${credits.keyMasked || '--'} · 月额度 ${credits.monthlyPoints || '--'} 积分 · 已用 ${credits.spentPoints || '--'} · 预占 ${credits.reservedPoints || '--'} · 点击刷新`
})
const BALANCE_AUTO_REFRESH_MS = 5 * 60_000
const refreshBalance = () => {
  if (!auth.user?.mustChangePassword && document.visibilityState === 'visible') {
    void auth.loadAllInOneCredits()
  }
}
const refreshBalanceIfStale = () => {
  const updatedAt = Date.parse(auth.allInOneCredits?.updatedAt || '')
  if (
    !auth.allInOneCredits ||
    !Number.isFinite(updatedAt) ||
    Date.now() - updatedAt >= BALANCE_AUTO_REFRESH_MS
  )
    refreshBalance()
}
const refreshBalanceWhenVisible = () => {
  if (document.visibilityState === 'visible') refreshBalanceIfStale()
}
let refreshTimer = 0
onMounted(() => {
  window.addEventListener('focus', refreshBalanceIfStale)
  document.addEventListener('visibilitychange', refreshBalanceWhenVisible)
  refreshTimer = window.setInterval(refreshBalanceIfStale, BALANCE_AUTO_REFRESH_MS)
  if (!auth.allInOneCredits) refreshBalance()
})
onBeforeUnmount(() => {
  window.removeEventListener('focus', refreshBalanceIfStale)
  document.removeEventListener('visibilitychange', refreshBalanceWhenVisible)
  window.clearInterval(refreshTimer)
})
</script>

<template>
  <header class="app-header">
    <RouterLink class="brand" to="/projects" aria-label="返回镜序 MV 工作台">
      <span class="brand-mark" aria-hidden="true">↗</span>
      <span class="brand-name">镜序 MV 工作台</span>
      <span class="beta">内测版</span>
    </RouterLink>
    <div class="header-actions">
      <DeploymentBadge />
      <button
        class="balance-pill all-in-one"
        :title="allInOneTitle"
        @click="void auth.loadAllInOneCredits(true)"
      >
        <span class="balance-icon" aria-hidden="true">◎</span>
        <span class="balance-provider">All in one</span>
        <span class="balance-value">{{ auth.allInOneCredits?.remainingDisplay || '--' }}</span>
        <span class="balance-key">积分</span>
      </button>
      <AccountMenu />
    </div>
  </header>
</template>

<style scoped>
.app-header {
  position: relative;
  z-index: var(--z-library-controls);
  display: flex;
  flex: 0 0 auto;
  align-items: center;
  justify-content: space-between;
  height: 58px;
  margin: 10px 14px 0;
  padding: 0 12px 0 10px;
  border: 1px solid var(--palette-eaded4);
  border-radius: var(--radius-lg);
  background: linear-gradient(
    180deg,
    var(--palette-rgba-255-255-255-0-99),
    var(--palette-rgba-255-248-242-0-96)
  );
  box-shadow:
    0 8px 24px var(--palette-rgba-91-64-42-0-07),
    inset 0 1px 0 var(--palette-ffffff);
}
.brand {
  display: flex;
  min-width: 0;
  align-items: center;
  gap: 10px;
  color: var(--palette-201c19);
  text-decoration: none;
}
.brand-mark {
  display: grid;
  width: 34px;
  height: 34px;
  place-items: center;
  border-radius: var(--radius-md);
  background: var(--primary-gradient);
  color: var(--palette-ffffff);
  font-size: 20px;
  font-weight: 700;
  box-shadow: 0 5px 12px var(--palette-rgba-255-100-39-0-2);
}
.brand-name {
  font-size: 16px;
  font-weight: 750;
  letter-spacing: 0.01em;
}
.beta {
  padding: 3px 7px;
  border-radius: var(--radius-sm);
  background: var(--primary-light);
  color: var(--primary);
  font-size: 10px;
  font-weight: 650;
}
.header-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}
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
.balance-pill {
  display: flex;
  align-items: center;
  gap: 7px;
  padding: 0 12px;
  font: inherit;
}
.balance-pill:hover,
.user-trigger:hover {
  border-color: var(--palette-f0b28f);
  background: var(--palette-ffffff);
}
.balance-pill.loading {
  opacity: 0.65;
}
.balance-icon {
  display: grid;
  width: 21px;
  height: 21px;
  place-items: center;
  border-radius: 50%;
  background: var(--primary-light);
  color: var(--primary);
  font-size: 15px;
  font-weight: 800;
}
.balance-value {
  min-width: 48px;
  text-align: right;
  font-size: 13px;
  font-weight: 650;
  font-variant-numeric: tabular-nums;
}
.balance-provider {
  white-space: nowrap;
  flex-shrink: 0;
  color: var(--text-secondary);
  font-size: 11px;
  font-weight: 650;
}
.balance-key {
  padding-left: 7px;
  border-left: 1px solid var(--palette-f0e4d9);
  color: var(--palette-a09186);
  font-size: 11px;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}
@media (max-width: 640px) {
  .app-header {
    margin: 6px 8px 0;
  }
  .brand-name {
    font-size: var(--font-md);
  }
  .beta {
    display: none;
  }
  .balance-pill {
    padding: 0 8px;
  }
  .balance-value {
    min-width: 38px;
  }
  .balance-key {
    display: none;
  }
}
</style>
