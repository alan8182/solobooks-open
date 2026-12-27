<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import {
  defineComponent,
  h,
  onMounted,
  ref,
  shallowRef,
  watch,
  type Component,
  type ShallowRef,
} from 'vue'
import { useRouter } from 'vue-router'
import { onKeyStroke, useMediaQuery, useStorage } from '@vueuse/core'
import { NDrawer, NDrawerContent } from 'naive-ui'
import { useAuthStore } from '@/stores/auth'
import { useEntryStore } from '@/stores/entry'
import { useFirmStore } from '@/stores/firm'
import { shouldOpenL0Modal, useGuideStateStore } from '@/stores/guideState'
import { useTabsStore } from '@/stores/tabs'
import { resolveActiveTab } from '@/utils/tabPages'
import { isSettingsPath } from '@/utils/settingsNav'
import SetupWelcomeModal from '@/components/business/SetupWelcomeModal.vue'
import Sidebar from './Sidebar.vue'
import Navbar from './Navbar.vue'
import PageTabs from './PageTabs.vue'
import QuotaLowBanner from './QuotaLowBanner.vue'
import FirmClientBanner from './FirmClientBanner.vue'
import DemoSandboxBanner from './DemoSandboxBanner.vue'
import WorkspaceViewNotice from './WorkspaceViewNotice.vue'
import WorkspaceViewSwitch from '@/components/layout/WorkspaceViewSwitch.vue'
import GlobalSearch from '@/components/GlobalSearch.vue'

const router = useRouter()
const authStore = useAuthStore()
const firmStore = useFirmStore()
const entryStore = useEntryStore()
const sidebarCollapsed = useStorage('solo:sidebar-collapsed', false)
const mobileNavOpen = ref(false)
const isMobile = useMediaQuery('(max-width: 1024px)')
const initializing = ref(true)
const showSearch = ref(false)

const L0_USER_SEEN_PREFIX = 'solo:l0-seen:'
const L0_REPLAY_KEY = 'solo:l0-replay'
const L0_SHOWN_KEY = 'solo:l0-shown'
const LEGACY_DISMISS_PREFIX = 'solo:setup-hint-dismissed:'

const guideStore = useGuideStateStore()
const showWelcome = ref(false)
const tabsStore = useTabsStore()

/**
 * 让 <KeepAlive :include> 能按「路由 name」精确命中。
 *
 * <script setup> 写出来的页面没有 name 选项，include 根本匹配不到它们；
 * 与其给十几个页面逐个加 defineOptions，不如在这里套一层同名壳：
 * include 比较的是壳的名字，壳再把真正的页面渲染出来。页面文件零改动。
 *
 * holder 是可写的，HMR 换了组件也会跟着换，不会把旧版本焊死在缓存里。
 */
const viewShells = new Map<string, { shell: Component; holder: ShallowRef<Component | null> }>()

function viewShell(target: Component | undefined, name: unknown): Component | null {
  if (!target) return null
  const key = String(name ?? 'anonymous')
  const cached = viewShells.get(key)
  if (cached) {
    cached.holder.value = target
    return cached.shell
  }
  const holder = shallowRef<Component | null>(target)
  const shell = defineComponent({
    name: key,
    setup: () => () => (holder.value ? h(holder.value) : null),
  })
  viewShells.set(key, { shell, holder })
  return shell
}

function shellName(name: unknown, path: string): unknown {
  return isSettingsPath(path) ? 'SettingsLayout' : name
}

/** 手动刷新某页时 token 变化 → key 变化 → 页面重新挂载、重新拉数据 */
function viewKey(name: unknown, path: string): string {
  // 设置中心子页共用外层 SettingsLayout 壳：切换设置子项不重挂载外层壳，
  // 仅在切换公司（scopeEpoch 推进）时整体重建
  if (isSettingsPath(path)) {
    return `SettingsLayout:${tabsStore.scopeEpoch}`
  }
  // scopeEpoch 由切换公司推进：当前页（含详情页/设置页）必须换 key 重挂载，
  // 否则 reset()+open() 同 tick 完成，KeepAlive 复用旧实例，页面还是上一套账的数据
  return `${String(name ?? path)}:${tabsStore.reloadToken(resolveActiveTab(path))}:${tabsStore.scopeEpoch}`
}

/**
 * L0 起跑线：首次登录时的欢迎与分流引导。
 *
 * 仅两种合法触发：
 * 1. /guide 的「重看新手引导」（主动触发）
 * 2. 纯演示账套且未建立任何真实账套的新用户在 14 天内首次访问（被动分流）
 * 若用户已经手动设置了真实账套，绝不再单独强弹分流卡片。
 */
function maybeOpenL0() {
  try {
    sessionStorage.removeItem('solo:setup-password-hint')
  } catch { /* ignore */ }

  const isReplay = sessionStorage.getItem(L0_REPLAY_KEY) === '1'
  if (isReplay) {
    sessionStorage.removeItem(L0_REPLAY_KEY)
    showWelcome.value = true
    return
  }

  guideStore.load()
  const userId = authStore.user?.user_id || authStore.userId || ''
  const currentCompany = authStore.companies.find((item) => item.company_id === authStore.currentCompanyId)
  const hasManualCompany = authStore.companies.some((item) => !item.isDemo)
  const isCurrentDemo = Boolean(currentCompany?.isDemo)

  let userL0Seen = false
  let legacyDismissed = false
  try {
    userL0Seen = Boolean(userId && localStorage.getItem(`${L0_USER_SEEN_PREFIX}${userId}`) === '1')
    legacyDismissed = Boolean(userId && localStorage.getItem(`${LEGACY_DISMISS_PREFIX}${userId}`) === '1')
  } catch { /* ignore */ }

  const sessionShown = sessionStorage.getItem(L0_SHOWN_KEY) === '1'

  const shouldOpen = shouldOpenL0Modal({
    isReplay: false,
    hasManualCompany,
    isCurrentDemo,
    l0SeenAt: guideStore.state.l0SeenAt,
    userL0Seen,
    legacyDismissed,
    sessionShown,
    companyCreatedAt: currentCompany?.created_at,
  })

  if (!shouldOpen) return

  guideStore.markL0Seen()
  try {
    if (userId) localStorage.setItem(`${L0_USER_SEEN_PREFIX}${userId}`, '1')
  } catch { /* ignore */ }
  sessionStorage.setItem(L0_SHOWN_KEY, '1')
  showWelcome.value = true
}

onKeyStroke('k', (e) => {
  if (e.ctrlKey || e.metaKey) {
    e.preventDefault()
    showSearch.value = !showSearch.value
  }
})

function toggleSidebar() {
  if (isMobile.value) {
    mobileNavOpen.value = true
    return
  }
  sidebarCollapsed.value = !sidebarCollapsed.value
}

watch(isMobile, (mobile) => {
  if (!mobile) mobileNavOpen.value = false
})

onMounted(async () => {
  // 加载态必须在任何出口收敛：早先的两个 return 不清 initializing，
  // 一旦跳转被路由守卫弹回当前路由（登录态判定分裂），页面就永远停在「加载中...」。
  try {
    if (!authStore.isAuthenticated) {
      router.push('/login')
      return
    }
    try {
      await authStore.fetchProfile()
    } catch {
      router.push('/login')
      return
    }

    void firmStore.ensureLoaded()

    try {
      await entryStore.fetchEntries()
    } catch (error) {
      console.error('Failed to load ledger entries during app initialization', error)
    }

    maybeOpenL0()
  } finally {
    initializing.value = false
  }
})
</script>

<template>
  <div v-if="initializing" class="loading-screen">
    <div class="loading-spinner" />
    <p>加载中...</p>
  </div>

  <div v-else class="app-layout">
    <Sidebar class="no-print" :collapsed="sidebarCollapsed" @toggle="toggleSidebar" />
    <div class="main-area" :class="{ collapsed: sidebarCollapsed }">
      <Navbar class="no-print" @toggle-sidebar="toggleSidebar" @open-search="showSearch = true" />
      <PageTabs />
      <main class="content" data-page-scroll>
        <DemoSandboxBanner />
        <FirmClientBanner />
        <WorkspaceViewNotice />
        <QuotaLowBanner />
        <!-- 标签保活：只有开着的标签在 include 里，关掉即释放内存 -->
        <router-view v-slot="{ Component, route: current }">
          <keep-alive :include="tabsStore.cachedViews" :max="14">
            <component
              :is="viewShell(Component, shellName(current.name, current.path))"
              :key="viewKey(current.name, current.path)"
            />
          </keep-alive>
        </router-view>
      </main>
    </div>
    <GlobalSearch v-if="showSearch" @close="showSearch = false" />

    <NDrawer v-model:show="mobileNavOpen" placement="left" :width="280" :trap-focus="true">
      <NDrawerContent
        title="导航"
        closable
        :native-scrollbar="false"
        body-content-style="padding: 0; height: 100%; display: flex; flex-direction: column;"
      >
        <div class="mobile-view-switch">
          <WorkspaceViewSwitch />
        </div>
        <Sidebar
          mobile
          :collapsed="false"
          @navigate="mobileNavOpen = false"
        />
      </NDrawerContent>
    </NDrawer>

    <!-- L0 起跑线：首次登录唯一的一次引导（昵称/密码已并入其中一步） -->
    <SetupWelcomeModal v-model:show="showWelcome" />
  </div>
</template>

<style scoped>
.loading-screen {
  min-height: 100vh;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 16px;
  color: var(--solo-text-secondary);
  background: var(--solo-bg-page);
}
.loading-spinner {
  width: 36px;
  height: 36px;
  border: 3px solid rgba(99, 102, 241, 0.1);
  border-top-color: var(--solo-primary);
  border-radius: 50%;
  animation: spin 0.8s cubic-bezier(0.4, 0, 0.2, 1) infinite;
}
@keyframes spin {
  to { transform: rotate(360deg); }
}
.mobile-view-switch {
  flex-shrink: 0;
  padding: 12px 16px 4px;
  border-bottom: 1px solid var(--solo-border-light);
}
.app-layout {
  display: flex;
  /* 高度锁死在视口，让 .content 成为真正的滚动区。
     原来是 min-height: 100vh —— 内容一高容器跟着长，.content 的
     overflow-y:auto 永远不触发，于是它变成了一个"不滚动的滚动容器"，
     里面的 position: sticky 全部失效（凭证列表的日期组头就栽在这）。
     侧栏是 fixed、导航栏在流内，锁定高度对它们没有影响。 */
  height: 100vh;
  background-color: var(--solo-bg-page);
  position: relative;
  overflow: hidden;
}
.main-area {
  flex: 1;
  margin-left: var(--sidebar-width);
  display: flex;
  flex-direction: column;
  transition: margin-left 0.3s cubic-bezier(0.4, 0, 0.2, 1);
  position: relative;
  z-index: 2;
  min-width: 0;
  /* flex 子项默认 min-height:auto，会撑破父容器导致内部不滚动 */
  min-height: 0;
}
.main-area.collapsed {
  margin-left: var(--sidebar-collapsed-width);
}
.content {
  flex: 1;
  /* 纵向 padding 必须为 0：这里是滚动容器，一旦它有 padding-top，
     position: sticky 的元素会吸附在 padding 内侧，padding 那一条永远
     空着，滚过去的内容会从缝里露出来。页面顶部留白改由
     layout.css 的 `.content > *` 提供（跟着内容一起滚走）。 */
  padding: 0 40px;
  overflow-y: auto;
}
@media (max-width: 768px) {
  .content {
    padding: 0 16px;
  }
}
@media (max-width: 1024px) {
  .main-area,
  .main-area.collapsed {
    margin-left: 0;
  }
}
</style>
