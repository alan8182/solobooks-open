<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { computed } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useAuthStore } from '@/stores/auth'
import { filterSettingsNavGroups, type SettingsNavItem } from '@/utils/settingsNav'

const route = useRoute()
const router = useRouter()
const authStore = useAuthStore()

const navGroups = computed(() => filterSettingsNavGroups(authStore.currentRole))

const currentCompanyName = computed(() => {
  if (!authStore.currentCompanyId) return ''
  return authStore.companies.find((c) => c.company_id === authStore.currentCompanyId)?.name ?? ''
})

function isItemActive(item: SettingsNavItem): boolean {
  if (item.path === '/mine') return route.path === '/mine'
  return route.path === item.path || route.path.startsWith(`${item.path}/`)
}

function go(path: string) {
  if (route.path === path) return
  void router.push(path)
}
</script>

<template>
  <div class="settings-shell">
    <!-- 桌面端左侧二级导航；< 1120px 切为顶部横向滚动导航条 -->
    <aside class="settings-rail" aria-label="设置中心导航">
      <div class="rail-header">
        <span class="rail-title">设置中心</span>
        <span v-if="currentCompanyName" class="rail-company" :title="currentCompanyName">
          {{ currentCompanyName }}
        </span>
      </div>

      <nav class="rail-nav">
        <section v-for="group in navGroups" :key="group.key" class="rail-group">
          <div class="rail-group-label">
            <span>{{ group.label }}</span>
            <span v-if="group.scope === 'personal'" class="rail-scope-tag">账号</span>
          </div>
          <div class="rail-items">
            <button
              v-for="item in group.items"
              :key="item.path"
              type="button"
              class="rail-item"
              :class="{ active: isItemActive(item) }"
              :aria-current="isItemActive(item) ? 'page' : undefined"
              @click="go(item.path)"
            >
              <i :class="[item.icon, 'rail-item-icon']" aria-hidden="true" />
              <span class="rail-item-label">{{ item.label }}</span>
            </button>
          </div>
        </section>
      </nav>
    </aside>

    <div class="settings-main">
      <router-view />
    </div>
  </div>
</template>

<style scoped>
.settings-shell {
  max-width: var(--page-width-wide);
  margin: 0 auto;
  display: flex;
  align-items: flex-start;
  gap: 24px;
  width: 100%;
  box-sizing: border-box;
}

.settings-rail {
  width: 200px;
  flex-shrink: 0;
  position: sticky;
  top: 20px;
  background: var(--solo-bg-card);
  border: 1px solid var(--solo-border);
  border-radius: var(--solo-radius-lg);
  padding: 14px 10px;
  box-sizing: border-box;
}

.rail-header {
  padding: 2px 8px 12px;
  margin-bottom: 10px;
  border-bottom: 1px solid var(--solo-border-light);
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.rail-title {
  font-size: 14px;
  font-weight: 700;
  color: var(--solo-text-primary);
}

.rail-company {
  font-size: 11.5px;
  color: var(--solo-text-muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.rail-nav {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.rail-group {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.rail-group-label {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0 8px 4px;
  font-size: 11px;
  font-weight: 600;
  color: var(--solo-text-muted);
  letter-spacing: 0.4px;
}

.rail-scope-tag {
  font-size: 10px;
  font-weight: 500;
  padding: 0 5px;
  border-radius: var(--solo-radius-sm);
  background: var(--solo-bg-soft);
  color: var(--solo-text-secondary);
  line-height: 16px;
}

.rail-items {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.rail-item {
  display: flex;
  align-items: center;
  gap: 9px;
  width: 100%;
  min-height: 34px;
  padding: 7px 10px;
  border: 0;
  border-radius: var(--solo-radius);
  background: transparent;
  color: var(--solo-text-secondary);
  font: inherit;
  font-size: 13px;
  font-weight: 500;
  text-align: left;
  cursor: pointer;
  transition: background-color 140ms ease-out, color 140ms ease-out;
}

.rail-item:hover {
  background: var(--solo-bg-soft);
  color: var(--solo-text-primary);
}

.rail-item.active {
  background: var(--solo-bg-blue-soft);
  color: var(--solo-primary);
  font-weight: 600;
}

.rail-item-icon {
  font-size: 15px;
  width: 16px;
  text-align: center;
  flex-shrink: 0;
}

.rail-item-label {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.settings-main {
  flex: 1;
  min-width: 0;
}

/* 设置中心内子页与左侧导航顶边对齐，去掉子页多余的外层 padding 和居中缩进 */
.settings-main :deep(> div) {
  max-width: 100%;
  margin: 0;
  padding-top: 0;
  padding-left: 0;
  padding-right: 0;
}

@media (max-width: 1120px) {
  .settings-shell {
    flex-direction: column;
    gap: 16px;
  }

  .settings-rail {
    position: static;
    width: 100%;
    padding: 10px 12px;
  }

  .rail-header {
    display: none;
  }

  .rail-nav {
    flex-direction: row;
    align-items: center;
    gap: 6px;
    overflow-x: auto;
    scrollbar-width: none;
  }

  .rail-nav::-webkit-scrollbar {
    display: none;
  }

  .rail-group {
    flex-direction: row;
    align-items: center;
    gap: 4px;
    flex-shrink: 0;
  }

  .rail-group + .rail-group {
    padding-left: 8px;
    border-left: 1px solid var(--solo-border-light);
  }

  .rail-group-label {
    display: none;
  }

  .rail-items {
    flex-direction: row;
    gap: 4px;
  }

  .rail-item {
    width: auto;
    min-height: 32px;
    padding: 5px 10px;
    white-space: nowrap;
  }
}
</style>
