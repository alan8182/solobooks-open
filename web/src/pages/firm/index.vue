<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import {
  NAlert,
  NButton,
  NForm,
  NFormItem,
  NInput,
  NModal,
  NPopconfirm,
  NSelect,
  NSpace,
  NSpin,
  NTooltip,
  type SelectOption,
  useMessage,
} from 'naive-ui'
import {
  addFirmMember,
  assignFirmClient,
  createFirm,
  createFirmClient,
  createTeamInviteToken,
  listFirmClients,
  listFirmMembers,
  regenerateClaimToken,
  unbindFirmClient,
  updateFirmMember,
  type FirmClientItem,
  type FirmClientSummary,
  type FirmMemberItem,
  type FirmRole,
} from '@/api/firm'
import { useAuthStore } from '@/stores/auth'
import { useFirmStore } from '@/stores/firm'
import { getCurrentMonth } from '@/utils/format'

const router = useRouter()
const message = useMessage()
const authStore = useAuthStore()
const firmStore = useFirmStore()

const activeTab = ref<'clients' | 'members'>('clients')
const selectedMonth = ref(getCurrentMonth())
const keyword = ref('')
const accountantFilter = ref<string | null>(null)
const quickFilter = ref<'all' | 'pendingReview' | 'unsubmitted' | 'closed'>('all')

const clientsLoading = ref(false)
const membersLoading = ref(false)
const clients = ref<FirmClientItem[]>([])
const summary = ref<FirmClientSummary>({
  total: 0,
  unsubmitted: 0,
  pendingReview: 0,
  returned: 0,
  closed: 0,
  unclaimed: 0,
  unassigned: 0,
})
const members = ref<FirmMemberItem[]>([])

const isAdmin = computed(() => firmStore.isAdmin)
const activeMembers = computed(() => members.value.filter((m) => m.status === 'active'))
const completionRate = computed(() =>
  summary.value.total > 0 ? Math.round((summary.value.closed / summary.value.total) * 100) : 0,
)
const hasActiveFilters = computed(
  () =>
    quickFilter.value !== 'all' ||
    Boolean(keyword.value.trim()) ||
    Boolean(accountantFilter.value),
)

const monthOptions = computed<SelectOption[]>(() => {
  const opts: SelectOption[] = []
  const now = new Date()
  for (let i = 0; i < 12; i++) {
    const d = new Date(now.getFullYear(), now.getMonth() - i, 1)
    const ym = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`
    opts.push({ label: `${ym} 账期`, value: ym })
  }
  return opts
})

const accountantFilterOptions = computed<SelectOption[]>(() => [
  { label: '全部主办会计', value: '' },
  { label: '未分配会计', value: 'unassigned' },
  ...activeMembers.value.map((m) => ({
    label: `${m.displayName}（${m.assignedClientCount} 户）`,
    value: m.userId,
  })),
])

const assignOptions = computed<SelectOption[]>(() =>
  activeMembers.value.map((m) => ({
    label: m.role === 'admin' ? `${m.displayName}（主管）` : m.displayName,
    value: m.userId,
  })),
)

// ── 创建机构 ──
const createFirmName = ref('')
const createFirmDisplayName = ref('')
const creatingFirm = ref(false)

// ── 路径 A：代建客户账套 ──
const showCreateClient = ref(false)
const creatingClient = ref(false)
const createClientForm = ref({
  name: '',
  taxpayerType: 'small_scale',
  companyType: 'llc',
  startDate: `${getCurrentMonth()}-01`,
  assignedAccountantId: null as string | null,
  serviceTag: '代理记账',
  note: '',
})
const createdClaimUrl = ref('')
const createdClientName = ref('')

// ── 路径 B：机构绑定码弹窗 ──
const showBindCodeModal = ref(false)

// ── 团队成员：添加会计 ──
const showAddMember = ref(false)
const addingMember = ref(false)
const addMemberForm = ref({
  phone: '',
  displayName: '',
  role: 'accountant' as FirmRole,
})

// ── 团队成员：离职停用并交接客户 ──
const showOffboardModal = ref(false)
const offboardTarget = ref<FirmMemberItem | null>(null)
const offboardReassignTo = ref<string | null>(null)
const offboarding = ref(false)

const offboardTargetOptions = computed<SelectOption[]>(() =>
  activeMembers.value
    .filter((m) => m.userId !== offboardTarget.value?.userId)
    .map((m) => ({
      label: `${m.displayName}（当前 ${m.assignedClientCount} 户）`,
      value: m.userId,
    })),
)

const enteringCompanyId = ref<string | null>(null)
const assigningCompanyId = ref<string | null>(null)

function apiError(err: unknown, fallback: string): string {
  const detail = (err as { response?: { data?: { detail?: unknown } } } | undefined)?.response?.data?.detail
  if (typeof detail === 'string' && detail) return detail
  if (detail && typeof detail === 'object' && 'message' in detail) {
    return String((detail as { message?: string }).message || fallback)
  }
  return fallback
}

async function copyText(text: string, label: string) {
  if (!text) return
  try {
    await navigator.clipboard.writeText(text)
    message.success(`${label}已复制`)
  } catch {
    message.info(`${label}：${text}`)
  }
}

function buildClaimUrl(token: string): string {
  return `${window.location.origin}/firm/claim/${encodeURIComponent(token)}`
}

const copyingTeamInvite = ref(false)
async function handleCopyTeamInviteLink() {
  copyingTeamInvite.value = true
  try {
    const resp = await createTeamInviteToken()
    const url = `${window.location.origin}/firm/join/${encodeURIComponent(resp.inviteToken)}`
    await copyText(url, '团队邀请链接（14 天内有效，可直接发到内部群）')
  } catch (err) {
    message.error(apiError(err, '生成团队邀请链接失败'))
  } finally {
    copyingTeamInvite.value = false
  }
}

function resetClientFilters() {
  quickFilter.value = 'all'
  keyword.value = ''
  accountantFilter.value = null
  void loadClients()
}

async function loadClients() {
  if (!firmStore.hasFirm) return
  clientsLoading.value = true
  try {
    const params: Record<string, string> = { month: selectedMonth.value }
    if (keyword.value.trim()) params.keyword = keyword.value.trim()
    if (isAdmin.value && accountantFilter.value) params.accountantId = accountantFilter.value
    if (quickFilter.value === 'pendingReview') {
      params.reviewStatus = 'submitted'
    } else if (quickFilter.value === 'closed') {
      params.periodStatus = 'closed'
    }
    const resp = await listFirmClients(params)
    summary.value = resp.summary
    if (quickFilter.value === 'unsubmitted') {
      clients.value = resp.items.filter(
        (item) => item.periodStatus !== 'closed' && item.reviewStatus !== 'submitted',
      )
    } else {
      clients.value = resp.items
    }
  } catch (err) {
    message.error(apiError(err, '加载客户列表失败'))
  } finally {
    clientsLoading.value = false
  }
}

async function loadMembers() {
  if (!firmStore.hasFirm) return
  membersLoading.value = true
  try {
    const resp = await listFirmMembers()
    members.value = resp.items
  } catch (err) {
    message.error(apiError(err, '加载团队成员失败'))
  } finally {
    membersLoading.value = false
  }
}

async function loadAll() {
  await firmStore.ensureLoaded(true)
  if (!firmStore.hasFirm) return
  await Promise.all([loadClients(), loadMembers()])
}

onMounted(async () => {
  if (!authStore.user && authStore.isAuthenticated) {
    await authStore.fetchProfile().catch(() => {})
  }
  createFirmDisplayName.value = authStore.user?.nickname || ''
  await loadAll()
})

watch([selectedMonth, accountantFilter, quickFilter], () => {
  void loadClients()
})

async function handleCreateFirm() {
  if (!createFirmName.value.trim()) {
    message.warning('请输入财税机构名称')
    return
  }
  creatingFirm.value = true
  try {
    await createFirm({
      name: createFirmName.value.trim(),
      displayName: createFirmDisplayName.value.trim(),
    })
    message.success('财税机构已创建')
    await loadAll()
  } catch (err) {
    message.error(apiError(err, '创建机构失败'))
  } finally {
    creatingFirm.value = false
  }
}

function openCreateClientModal() {
  createdClaimUrl.value = ''
  createdClientName.value = ''
  createClientForm.value = {
    name: '',
    taxpayerType: 'small_scale',
    companyType: 'llc',
    startDate: `${selectedMonth.value}-01`,
    assignedAccountantId: null,
    serviceTag: '代理记账',
    note: '',
  }
  showCreateClient.value = true
}

async function handleCreateClient() {
  if (!createClientForm.value.name.trim()) {
    message.warning('请输入客户企业名称')
    return
  }
  creatingClient.value = true
  try {
    const resp = await createFirmClient({
      name: createClientForm.value.name.trim(),
      taxpayerType: createClientForm.value.taxpayerType,
      companyType: createClientForm.value.companyType,
      startDate: createClientForm.value.startDate,
      assignedAccountantId: createClientForm.value.assignedAccountantId,
      serviceTag: createClientForm.value.serviceTag.trim(),
      note: createClientForm.value.note.trim(),
    })
    createdClientName.value = resp.companyName
    createdClaimUrl.value = buildClaimUrl(resp.claimToken)
    message.success(`已为「${resp.companyName}」建好账套`)
    await Promise.all([loadClients(), loadMembers()])
  } catch (err) {
    message.error(apiError(err, '代建客户账套失败'))
  } finally {
    creatingClient.value = false
  }
}

async function handleCopyClaimLink(item: FirmClientItem) {
  try {
    const resp = await regenerateClaimToken(item.companyId)
    await copyText(buildClaimUrl(resp.claimToken), `「${item.companyName}」认领链接`)
  } catch (err) {
    message.error(apiError(err, '生成认领链接失败'))
  }
}

async function handleAssignChange(item: FirmClientItem, nextAccountantId: string | null) {
  assigningCompanyId.value = item.companyId
  try {
    await assignFirmClient(item.companyId, nextAccountantId || null)
    message.success(`已更新「${item.companyName}」的主办会计`)
    await Promise.all([loadClients(), loadMembers()])
  } catch (err) {
    message.error(apiError(err, '分配主办会计失败'))
  } finally {
    assigningCompanyId.value = null
  }
}

async function handleUnbindClient(item: FirmClientItem) {
  try {
    await unbindFirmClient(item.companyId, '机构工作台解除绑定')
    message.success(`已解除与「${item.companyName}」的托管绑定`)
    await Promise.all([loadClients(), loadMembers()])
  } catch (err) {
    message.error(apiError(err, '解除绑定失败'))
  }
}

async function handleEnterClient(item: FirmClientItem) {
  enteringCompanyId.value = item.companyId
  try {
    await firmStore.enterClient(item.companyId)
    message.success(`已进入「${item.companyName}」账套`)
    if (item.reviewStatus === 'submitted') {
      await router.push({
        path: '/closing-wizard',
        query: { month: selectedMonth.value, step: '3' },
      })
    } else {
      await router.push('/')
    }
  } catch (err) {
    message.error(apiError(err, '进入客户账套失败'))
  } finally {
    enteringCompanyId.value = null
  }
}

async function handleAddMember() {
  if (!addMemberForm.value.phone.trim()) {
    message.warning('请输入会计手机号')
    return
  }
  addingMember.value = true
  try {
    await addFirmMember({
      phone: addMemberForm.value.phone.trim(),
      displayName: addMemberForm.value.displayName.trim(),
      role: addMemberForm.value.role,
    })
    showAddMember.value = false
    addMemberForm.value = { phone: '', displayName: '', role: 'accountant' }
    message.success('团队成员已添加')
    await loadMembers()
  } catch (err) {
    message.error(apiError(err, '添加团队成员失败'))
  } finally {
    addingMember.value = false
  }
}

async function handleToggleMemberRole(member: FirmMemberItem, nextRole: FirmRole) {
  try {
    await updateFirmMember(member.userId, { role: nextRole })
    message.success(`已将 ${member.displayName} 调整为${nextRole === 'admin' ? '主管' : '主办会计'}`)
    await loadMembers()
  } catch (err) {
    message.error(apiError(err, '修改角色失败'))
  }
}

function startDisableMember(member: FirmMemberItem) {
  if (member.assignedClientCount > 0) {
    offboardTarget.value = member
    offboardReassignTo.value = null
    showOffboardModal.value = true
    return
  }
  void executeDisableMember(member.userId)
}

async function executeDisableMember(userId: string, reassignToUserId?: string) {
  offboarding.value = true
  try {
    const resp = await updateFirmMember(userId, {
      status: 'disabled',
      reassignToUserId,
    })
    showOffboardModal.value = false
    offboardTarget.value = null
    message.success(
      resp.reassignedCount > 0
        ? `已停用该成员并交接 ${resp.reassignedCount} 家客户账套`
        : '已停用该成员',
    )
    await Promise.all([loadMembers(), loadClients()])
  } catch (err) {
    message.error(apiError(err, '停用成员失败'))
  } finally {
    offboarding.value = false
  }
}

async function handleReactivateMember(member: FirmMemberItem) {
  try {
    await updateFirmMember(member.userId, { status: 'active' })
    message.success(`已恢复 ${member.displayName} 的在职状态`)
    await loadMembers()
  } catch (err) {
    message.error(apiError(err, '恢复成员失败'))
  }
}

function reviewStatusMeta(item: FirmClientItem): {
  label: string
  tone: 'closed' | 'pending' | 'returned' | 'idle'
} {
  if (item.periodStatus === 'closed') return { label: '已关账', tone: 'closed' }
  if (item.reviewStatus === 'submitted') return { label: '待会计审核', tone: 'pending' }
  if (item.reviewStatus === 'returned') return { label: '已退回修改', tone: 'returned' }
  return { label: '未提交', tone: 'idle' }
}

function memberInitial(name: string): string {
  const clean = String(name || '').trim()
  return clean ? clean.slice(0, 1).toUpperCase() : '会'
}

function returnPersonalWorkspace() {
  firmStore.clearClientContext()
  router.push('/')
}
</script>

<template>
  <div class="firm-shell">
    <!-- 顶部栏：水平对齐 + 与正文等宽基准线 -->
    <header class="firm-topbar">
      <div class="firm-topbar-inner">
        <div class="firm-brand-group">
          <button
            type="button"
            class="firm-logo-btn"
            title="返回个人账本"
            @click="returnPersonalWorkspace"
          >
            <img src="/solo-logo.png" alt="梭罗记账" class="firm-brand-logo" />
          </button>

          <span class="firm-brand-divider" aria-hidden="true" />

          <div class="firm-identity">
            <span class="firm-name">{{ firmStore.firm?.name || '财税机构工作台' }}</span>
            <span v-if="firmStore.hasFirm" class="firm-role-chip" :class="{ 'is-admin': isAdmin }">
              {{ isAdmin ? '机构主管' : '主办会计' }}
            </span>
          </div>

          <nav v-if="firmStore.hasFirm" class="firm-nav" aria-label="工作台视图">
            <button
              type="button"
              class="firm-nav-item"
              :class="{ active: activeTab === 'clients' }"
              @click="activeTab = 'clients'"
            >
              <span>客户月结</span>
              <span class="firm-nav-count">{{ summary.total }}</span>
            </button>
            <button
              type="button"
              class="firm-nav-item"
              :class="{ active: activeTab === 'members' }"
              @click="activeTab = 'members'"
            >
              <span>团队成员</span>
              <span class="firm-nav-count">{{ activeMembers.length }}</span>
            </button>
          </nav>
        </div>

        <div class="firm-topbar-actions">
          <button
            v-if="firmStore.hasFirm && isAdmin && firmStore.firm?.bindCode"
            type="button"
            class="firm-code-chip"
            title="点击复制机构绑定码"
            @click="copyText(firmStore.firm.bindCode, '机构绑定码')"
          >
            <i class="ri-key-2-line" />
            <span class="firm-code-label">绑定码</span>
            <strong class="firm-code-value">{{ firmStore.firm.bindCode }}</strong>
            <i class="ri-file-copy-line firm-code-copy" />
          </button>

          <NSelect
            v-if="firmStore.hasFirm"
            v-model:value="selectedMonth"
            :options="monthOptions"
            size="small"
            class="firm-month-select"
          />

          <button type="button" class="firm-back-btn" @click="returnPersonalWorkspace">
            <i class="ri-arrow-left-up-line" />
            <span>返回个人账本</span>
          </button>
        </div>
      </div>
    </header>

    <main class="firm-main">
      <NSpin :show="firmStore.loading && !firmStore.loaded">
        <!-- 未开通机构引导 -->
        <div v-if="firmStore.loaded && !firmStore.hasFirm" class="firm-onboarding-wrap">
          <section class="firm-onboarding-card">
            <div class="firm-onboarding-head">
              <span class="firm-onboarding-icon" aria-hidden="true">
                <i class="ri-building-2-line" />
              </span>
              <div>
                <h1>开通财税机构工作台</h1>
                <p>面向合作财税工作室与代账团队：集中追踪客户月结进度、按人派单、一键穿透审账关账。</p>
              </div>
            </div>

            <div class="firm-onboarding-pillars">
              <div class="pillar-item">
                <i class="ri-shield-user-line" />
                <span>主管看全所、会计只看本人名下客户</span>
              </div>
              <div class="pillar-item">
                <i class="ri-git-branch-line" />
                <span>支持代建认领与老客户绑定码双入口</span>
              </div>
              <div class="pillar-item">
                <i class="ri-lock-2-line" />
                <span>老板提交审核自动写锁，会计复核后关账</span>
              </div>
            </div>

            <NForm label-placement="top" class="firm-onboarding-form">
              <NFormItem label="财税机构 / 工作室名称" required>
                <NInput v-model:value="createFirmName" placeholder="例如：精算财税工作室" maxlength="100" />
              </NFormItem>
              <NFormItem label="您在团队内的姓名 / 称呼">
                <NInput v-model:value="createFirmDisplayName" placeholder="例如：张主管" maxlength="40" />
              </NFormItem>
              <p class="legal-consent-note">
                开通即表示您确认代表所在机构遵守
                <a href="/agreement" target="_blank" rel="noreferrer">《服务协议》</a>
                中财税机构协作条款及
                <a href="/privacy" target="_blank" rel="noreferrer">《隐私政策》</a>。
              </p>
              <NSpace justify="end" style="margin-top: 12px;">
                <NButton @click="returnPersonalWorkspace">暂不开通</NButton>
                <NButton type="primary" :loading="creatingFirm" @click="handleCreateFirm">
                  立即开通工作台
                </NButton>
              </NSpace>
            </NForm>
          </section>
        </div>

        <!-- 已开通工作台主视图 -->
        <template v-else-if="firmStore.hasFirm">
          <!-- 视图 1：客户月结看板 -->
          <template v-if="activeTab === 'clients'">
            <div class="firm-page-head">
              <div>
                <h1 class="firm-page-title">{{ selectedMonth }} 月结看板</h1>
                <p class="firm-page-sub">
                  <template v-if="summary.total === 0">
                    尚未接入托管客户，可通过下方「代建客户账套」或「老客户绑定码」开始试点。
                  </template>
                  <template v-else>
                    共 {{ summary.total }} 户托管客户 · 已关账 {{ summary.closed }} 户（{{ completionRate }}%）
                    <template v-if="summary.pendingReview > 0"> · {{ summary.pendingReview }} 户待审核</template>
                    <template v-if="isAdmin && summary.unassigned > 0"> · {{ summary.unassigned }} 户待分配会计</template>
                  </template>
                </p>
              </div>

              <div v-if="isAdmin" class="firm-page-actions">
                <NButton secondary @click="showBindCodeModal = true">
                  <template #icon><i class="ri-qr-code-line" /></template>
                  老客户绑定码
                </NButton>
                <NButton type="primary" @click="openCreateClientModal">
                  <template #icon><i class="ri-add-line" /></template>
                  代建客户账套
                </NButton>
              </div>
            </div>

            <!-- 4 张 KPI 筛选卡 -->
            <section class="firm-kpi-grid" aria-label="月结进度汇总">
              <button
                type="button"
                class="firm-kpi-card"
                :class="{ active: quickFilter === 'all' }"
                @click="quickFilter = 'all'"
              >
                <span class="kpi-head">
                  <span class="kpi-dot is-neutral" />
                  <span class="kpi-label">全部托管客户</span>
                </span>
                <strong class="kpi-value">{{ summary.total }}</strong>
                <span class="kpi-foot">
                  <template v-if="isAdmin && summary.unassigned > 0">{{ summary.unassigned }} 户待分配</template>
                  <template v-else-if="summary.unclaimed > 0">{{ summary.unclaimed }} 户待老板认领</template>
                  <template v-else>{{ selectedMonth }} 账期</template>
                </span>
              </button>

              <button
                type="button"
                class="firm-kpi-card is-pending"
                :class="{ active: quickFilter === 'pendingReview' }"
                @click="quickFilter = 'pendingReview'"
              >
                <span class="kpi-head">
                  <span class="kpi-dot is-primary" />
                  <span class="kpi-label">待会计审核</span>
                </span>
                <strong class="kpi-value">{{ summary.pendingReview }}</strong>
                <span class="kpi-foot">老板已提交，待复核关账</span>
              </button>

              <button
                type="button"
                class="firm-kpi-card is-warn"
                :class="{ active: quickFilter === 'unsubmitted' }"
                @click="quickFilter = 'unsubmitted'"
              >
                <span class="kpi-head">
                  <span class="kpi-dot is-warning" />
                  <span class="kpi-label">未提交 / 已退回</span>
                </span>
                <strong class="kpi-value">{{ summary.unsubmitted }}</strong>
                <span class="kpi-foot">其中已退回 {{ summary.returned }} 户</span>
              </button>

              <button
                type="button"
                class="firm-kpi-card is-closed"
                :class="{ active: quickFilter === 'closed' }"
                @click="quickFilter = 'closed'"
              >
                <span class="kpi-head">
                  <span class="kpi-dot is-success" />
                  <span class="kpi-label">本月已关账</span>
                </span>
                <strong class="kpi-value">{{ summary.closed }}</strong>
                <div class="kpi-progress-row">
                  <div class="kpi-progress-track">
                    <div class="kpi-progress-fill" :style="{ width: `${completionRate}%` }" />
                  </div>
                  <span class="kpi-progress-num">{{ completionRate }}%</span>
                </div>
              </button>
            </section>

            <!-- 统一工作面板：筛选条 + 列表/双路径引导 -->
            <section class="firm-surface">
              <div class="surface-toolbar">
                <div class="surface-toolbar-left">
                  <NInput
                    v-model:value="keyword"
                    placeholder="搜索客户名称或服务标签"
                    clearable
                    size="small"
                    style="width: 240px;"
                    @keyup.enter="loadClients"
                    @clear="loadClients"
                  >
                    <template #prefix><i class="ri-search-line search-prefix-icon" /></template>
                  </NInput>

                  <NSelect
                    v-if="isAdmin"
                    v-model:value="accountantFilter"
                    :options="accountantFilterOptions"
                    placeholder="按主办会计筛选"
                    clearable
                    size="small"
                    style="width: 184px;"
                  />

                  <NButton v-if="hasActiveFilters" size="small" quaternary @click="resetClientFilters">
                    重置筛选
                  </NButton>
                </div>

                <div class="surface-toolbar-right">
                  <span class="surface-count">显示 {{ clients.length }} / {{ summary.total }} 户</span>
                  <NButton size="small" quaternary :loading="clientsLoading" @click="loadClients">
                    <template #icon><i class="ri-refresh-line" /></template>
                    刷新
                  </NButton>
                </div>
              </div>

              <NSpin :show="clientsLoading">
                <!-- 情况 1：机构刚开通，尚未接入任何客户（双路径清晰引导，不再重复堆按钮） -->
                <div v-if="summary.total === 0 && !clientsLoading" class="firm-empty-onboarding">
                  <div class="empty-onboarding-head">
                    <h2>接入首批客户账套</h2>
                    <p>根据客户是否已在使用梭罗记账，选择对应方式接入，接入后将自动出现在月结看板中。</p>
                  </div>

                  <div v-if="isAdmin" class="empty-path-grid">
                    <button type="button" class="empty-path-card is-primary" @click="openCreateClientModal">
                      <span class="path-badge">新客户推荐</span>
                      <div class="path-icon"><i class="ri-file-add-line" /></div>
                      <div class="path-copy">
                        <strong>代建客户账套</strong>
                        <span>由机构先建好账套并指派主办会计，生成一次性认领链接发给老板接管。</span>
                      </div>
                      <span class="path-cta">立即代建 <i class="ri-arrow-right-line" /></span>
                    </button>

                    <button type="button" class="empty-path-card" @click="showBindCodeModal = true">
                      <span class="path-badge is-soft">已有账套</span>
                      <div class="path-icon"><i class="ri-key-2-line" /></div>
                      <div class="path-copy">
                        <strong>发绑定码给老客户</strong>
                        <span>
                          将机构绑定码 <code>{{ firmStore.firm?.bindCode }}</code> 发给老板，老板在「主体管理 → 财税托管」输入即可。
                        </span>
                      </div>
                      <span class="path-cta">查看并复制 <i class="ri-arrow-right-line" /></span>
                    </button>
                  </div>

                  <div v-else class="empty-filtered-box">
                    <i class="ri-inbox-line empty-filtered-icon" />
                    <p>主管暂未为您分配托管客户，分配后将在此显示。</p>
                  </div>
                </div>

                <!-- 情况 2：有客户但当前筛选条件无匹配 -->
                <div v-else-if="clients.length === 0 && !clientsLoading" class="empty-filtered-box">
                  <i class="ri-filter-off-line empty-filtered-icon" />
                  <p>当前筛选条件下暂无匹配的客户账套</p>
                  <NButton size="small" secondary @click="resetClientFilters">查看全部客户</NButton>
                </div>

                <!-- 情况 3：客户月结列表 -->
                <div v-else class="table-scroll">
                  <table class="firm-table">
                    <thead>
                      <tr>
                        <th>客户企业</th>
                        <th>主办会计</th>
                        <th>{{ selectedMonth }} 月结状态</th>
                        <th>接入方式</th>
                        <th class="col-actions">操作</th>
                      </tr>
                    </thead>
                    <tbody>
                      <tr v-for="item in clients" :key="item.companyId">
                        <td>
                          <div class="client-name-cell">
                            <span class="client-name">{{ item.companyName }}</span>
                            <div v-if="item.serviceTag || (item.onboardingSource === 'firm_created' && !item.claimed)" class="client-tags">
                              <span v-if="item.serviceTag" class="mini-chip">{{ item.serviceTag }}</span>
                              <span
                                v-if="item.onboardingSource === 'firm_created' && !item.claimed"
                                class="mini-chip is-warn"
                              >
                                待老板认领
                              </span>
                            </div>
                          </div>
                        </td>
                        <td>
                          <NSelect
                            v-if="isAdmin"
                            :value="item.assignedAccountantId || null"
                            :options="assignOptions"
                            :loading="assigningCompanyId === item.companyId"
                            size="small"
                            clearable
                            placeholder="未分配"
                            style="width: 156px;"
                            @update:value="(val) => handleAssignChange(item, val)"
                          />
                          <span v-else class="cell-secondary">{{ item.assignedAccountantName || '未分配' }}</span>
                        </td>
                        <td>
                          <div class="status-cell">
                            <span class="status-badge" :class="`is-${reviewStatusMeta(item).tone}`">
                              <span class="status-dot" />
                              {{ reviewStatusMeta(item).label }}
                            </span>
                            <NTooltip v-if="item.reviewNote" trigger="hover">
                              <template #trigger>
                                <i class="ri-chat-1-line note-icon" />
                              </template>
                              {{ item.reviewNote }}
                            </NTooltip>
                          </div>
                        </td>
                        <td class="cell-secondary">
                          {{ item.onboardingSource === 'firm_created' ? '机构代建' : '老板自助绑定' }}
                        </td>
                        <td class="col-actions">
                          <NSpace justify="end" :size="6">
                            <NButton
                              type="primary"
                              size="small"
                              :secondary="item.reviewStatus !== 'submitted'"
                              :loading="enteringCompanyId === item.companyId"
                              @click="handleEnterClient(item)"
                            >
                              {{ item.reviewStatus === 'submitted' ? '审账关账' : '进入账套' }}
                            </NButton>

                            <NButton
                              v-if="isAdmin && item.onboardingSource === 'firm_created' && !item.claimed"
                              size="small"
                              quaternary
                              @click="handleCopyClaimLink(item)"
                            >
                              认领链接
                            </NButton>

                            <NPopconfirm
                              v-if="isAdmin"
                              positive-text="确认解绑"
                              negative-text="取消"
                              @positive-click="handleUnbindClient(item)"
                            >
                              <template #trigger>
                                <NButton size="small" quaternary type="error">解绑</NButton>
                              </template>
                              解除绑定后，主办会计与机构主管将立即失去「{{ item.companyName }}」的访问权，老板账套数据不受影响。
                            </NPopconfirm>
                          </NSpace>
                        </td>
                      </tr>
                    </tbody>
                  </table>
                </div>
              </NSpin>
            </section>
          </template>

          <!-- 视图 2：团队成员 -->
          <template v-else>
            <div class="firm-page-head">
              <div>
                <h1 class="firm-page-title">团队成员</h1>
                <p class="firm-page-sub">
                  当前在职 {{ activeMembers.length }} 人 · 主管可见全所客户并派单，主办会计仅可见本人名下客户。
                </p>
              </div>

              <div v-if="isAdmin" class="firm-page-actions">
                <NButton secondary :loading="copyingTeamInvite" @click="handleCopyTeamInviteLink">
                  <template #icon><i class="ri-links-line" /></template>
                  复制团队邀请链接
                </NButton>
                <NButton type="primary" @click="showAddMember = true">
                  <template #icon><i class="ri-user-add-line" /></template>
                  添加会计
                </NButton>
              </div>
            </div>

            <section class="firm-surface">
              <NSpin :show="membersLoading">
                <div class="table-scroll">
                  <table class="firm-table">
                    <thead>
                      <tr>
                        <th>成员</th>
                        <th>手机号</th>
                        <th>团队角色</th>
                        <th>负责客户</th>
                        <th>状态</th>
                        <th v-if="isAdmin" class="col-actions">操作</th>
                      </tr>
                    </thead>
                    <tbody>
                      <tr v-for="m in members" :key="m.userId">
                        <td>
                          <div class="member-cell">
                            <span class="member-avatar" :class="{ 'is-admin': m.role === 'admin' }">
                              {{ memberInitial(m.displayName) }}
                            </span>
                            <span class="client-name">{{ m.displayName }}</span>
                          </div>
                        </td>
                        <td class="cell-secondary tabular-num">{{ m.phone || '—' }}</td>
                        <td>
                          <span class="mini-chip" :class="{ 'is-primary': m.role === 'admin' }">
                            {{ m.role === 'admin' ? '机构主管' : '主办会计' }}
                          </span>
                        </td>
                        <td class="tabular-num">{{ m.assignedClientCount }} 户</td>
                        <td>
                          <span class="status-badge" :class="m.status === 'active' ? 'is-closed' : 'is-idle'">
                            <span class="status-dot" />
                            {{ m.status === 'active' ? '在职' : '已停用' }}
                          </span>
                        </td>
                        <td v-if="isAdmin" class="col-actions">
                          <NSpace justify="end" :size="6">
                            <template v-if="m.status === 'active'">
                              <NButton
                                size="small"
                                quaternary
                                @click="handleToggleMemberRole(m, m.role === 'admin' ? 'accountant' : 'admin')"
                              >
                                {{ m.role === 'admin' ? '设为主办会计' : '设为机构主管' }}
                              </NButton>
                              <NButton
                                size="small"
                                quaternary
                                type="error"
                                @click="startDisableMember(m)"
                              >
                                {{ m.assignedClientCount > 0 ? '交接并停用' : '停用' }}
                              </NButton>
                            </template>
                            <NButton
                              v-else
                              size="small"
                              secondary
                              @click="handleReactivateMember(m)"
                            >
                              恢复在职
                            </NButton>
                          </NSpace>
                        </td>
                      </tr>
                    </tbody>
                  </table>
                </div>
              </NSpin>
            </section>
          </template>
        </template>
      </NSpin>
    </main>

    <!-- 路径 A：代建客户账套弹窗 -->
    <NModal v-model:show="showCreateClient" preset="card" title="代建客户账套" style="width: 520px; max-width: 94vw;">
      <template v-if="createdClaimUrl">
        <NAlert type="success" :bordered="false" style="margin-bottom: 16px;">
          已为「{{ createdClientName }}」建好企业账套，请将下方一次性认领链接发给客户老板，老板点击登录后即可接管企业所有者权限。
        </NAlert>
        <div class="claim-url-box">
          <code>{{ createdClaimUrl }}</code>
        </div>
        <NSpace justify="end" style="margin-top: 16px;">
          <NButton @click="showCreateClient = false">关闭</NButton>
          <NButton type="primary" @click="copyText(createdClaimUrl, '认领链接')">复制认领链接</NButton>
        </NSpace>
      </template>

      <template v-else>
        <NForm label-placement="top">
          <NFormItem label="客户企业名称" required>
            <NInput v-model:value="createClientForm.name" placeholder="请输入营业执照全称" />
          </NFormItem>
          <NFormItem label="纳税人类型">
            <NSelect
              v-model:value="createClientForm.taxpayerType"
              :options="[
                { label: '小规模纳税人', value: 'small_scale' },
                { label: '一般纳税人', value: 'general' },
              ]"
            />
          </NFormItem>
          <NFormItem label="分配主办会计（选填）">
            <NSelect
              v-model:value="createClientForm.assignedAccountantId"
              :options="assignOptions"
              clearable
              placeholder="可稍后再分配"
            />
          </NFormItem>
          <NFormItem label="服务标签（选填）">
            <NInput v-model:value="createClientForm.serviceTag" placeholder="例如：代理记账 / 季报托管" />
          </NFormItem>
          <NFormItem label="内部备注（选填）">
            <NInput v-model:value="createClientForm.note" placeholder="仅机构内部可见" />
          </NFormItem>
        </NForm>
        <p class="legal-consent-note" style="margin-bottom: 14px;">
          创建即确认已取得该客户企业的合法授权，并同意
          <a href="/agreement" target="_blank" rel="noreferrer">《服务协议》</a>
          中财税机构代建与权属移交条款。
        </p>
        <NSpace justify="end">
          <NButton @click="showCreateClient = false">取消</NButton>
          <NButton type="primary" :loading="creatingClient" @click="handleCreateClient">
            创建并生成认领链接
          </NButton>
        </NSpace>
      </template>
    </NModal>

    <!-- 路径 B：机构绑定码弹窗 -->
    <NModal v-model:show="showBindCodeModal" preset="card" title="老客户自助绑定码" style="width: 460px; max-width: 94vw;">
      <p style="margin: 0 0 12px; font-size: 13px; color: var(--solo-text-secondary); line-height: 1.6;">
        如果客户老板已经在梭罗记账建好了自己的账套，只需将下方绑定码发给老板，由老板在「主体管理 → 财税托管」中输入绑定即可，无需重建账套。
      </p>
      <div class="big-bind-code">
        <span>{{ firmStore.firm?.bindCode }}</span>
        <NButton size="small" type="primary" secondary @click="copyText(firmStore.firm?.bindCode || '', '机构绑定码')">
          复制绑定码
        </NButton>
      </div>
    </NModal>

    <!-- 添加团队会计弹窗 -->
    <NModal v-model:show="showAddMember" preset="card" title="添加团队会计" style="width: 440px; max-width: 94vw;">
      <NForm label-placement="top">
        <NFormItem label="会计手机号" required>
          <NInput v-model:value="addMemberForm.phone" placeholder="请先让该会计用手机号登录一次梭罗记账" />
        </NFormItem>
        <NFormItem label="团队内姓名 / 称呼">
          <NInput v-model:value="addMemberForm.displayName" placeholder="例如：李主办" />
        </NFormItem>
        <NFormItem label="团队角色">
          <NSelect
            v-model:value="addMemberForm.role"
            :options="[
              { label: '主办会计（仅见分配给自己的客户）', value: 'accountant' },
              { label: '机构主管（可见全部客户并分配管理）', value: 'admin' },
            ]"
          />
        </NFormItem>
      </NForm>
      <NSpace justify="end">
        <NButton @click="showAddMember = false">取消</NButton>
        <NButton type="primary" :loading="addingMember" @click="handleAddMember">确认添加</NButton>
      </NSpace>
    </NModal>

    <!-- 离职停用并交接客户弹窗 -->
    <NModal
      v-model:show="showOffboardModal"
      preset="card"
      title="离职停用并交接客户"
      style="width: 460px; max-width: 94vw;"
    >
      <NAlert type="warning" :bordered="false" style="margin-bottom: 16px;">
        <strong>{{ offboardTarget?.displayName }}</strong> 名下当前负责
        <strong>{{ offboardTarget?.assignedClientCount }}</strong> 家客户账套。停用前请指定交接会计，系统将自动批量转移全部客户权限并留存审计记录。
      </NAlert>
      <NForm label-placement="top">
        <NFormItem label="交接给哪位在职同事" required>
          <NSelect
            v-model:value="offboardReassignTo"
            :options="offboardTargetOptions"
            placeholder="请选择接手的主办会计或主管"
          />
        </NFormItem>
      </NForm>
      <NSpace justify="end">
        <NButton @click="showOffboardModal = false">取消</NButton>
        <NButton
          type="error"
          :disabled="!offboardReassignTo"
          :loading="offboarding"
          @click="offboardTarget && executeDisableMember(offboardTarget.userId, offboardReassignTo || undefined)"
        >
          确认交接并停用
        </NButton>
      </NSpace>
    </NModal>
  </div>
</template>

<style scoped>
.firm-shell {
  min-height: 100vh;
  background: var(--solo-bg-page);
  display: flex;
  flex-direction: column;
}

/* ── 顶部栏：与主内容区严格同宽对齐，避免全局 .header-left 冲突 ── */
.firm-topbar {
  position: sticky;
  top: 0;
  z-index: 20;
  background: var(--solo-bg-card);
  border-bottom: 1px solid var(--solo-border);
}
.firm-topbar-inner {
  max-width: 1280px;
  height: 60px;
  margin: 0 auto;
  padding: 0 28px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  box-sizing: border-box;
}
.firm-brand-group {
  display: flex;
  flex-direction: row;
  align-items: center;
  gap: 12px;
  min-width: 0;
}
.firm-logo-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  padding: 0;
  border: none;
  background: transparent;
  cursor: pointer;
  flex-shrink: 0;
}
.firm-brand-logo {
  display: block;
  width: 28px;
  height: 28px;
  border-radius: 8px;
}
.firm-brand-divider {
  width: 1px;
  height: 18px;
  background: var(--solo-border);
  flex-shrink: 0;
}
.firm-identity {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}
.firm-name {
  font-size: 15px;
  font-weight: 650;
  color: var(--solo-text-primary);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.firm-role-chip {
  display: inline-flex;
  align-items: center;
  height: 20px;
  padding: 0 6px;
  border-radius: 4px;
  font-size: 11.5px;
  font-weight: 500;
  background: var(--solo-bg-soft);
  color: var(--solo-text-secondary);
  flex-shrink: 0;
}
.firm-role-chip.is-admin {
  background: var(--solo-bg-blue-soft);
  color: var(--solo-primary);
}

.firm-nav {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  margin-left: 16px;
  padding: 3px;
  border-radius: 8px;
  background: var(--solo-bg-soft);
}
.firm-nav-item {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 28px;
  padding: 0 11px;
  border: none;
  border-radius: 6px;
  background: transparent;
  color: var(--solo-text-secondary);
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
  transition: background-color 0.15s ease, color 0.15s ease;
}
.firm-nav-item:hover {
  color: var(--solo-text-primary);
}
.firm-nav-item.active {
  background: var(--solo-bg-card);
  color: var(--solo-primary);
  box-shadow: 0 1px 2px rgba(15, 23, 42, 0.06);
}
.firm-nav-count {
  font-size: 11.5px;
  font-variant-numeric: tabular-nums;
  opacity: 0.78;
}

.firm-topbar-actions {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-shrink: 0;
}
.firm-code-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 30px;
  padding: 0 10px;
  border-radius: 8px;
  border: 1px solid var(--solo-border);
  background: var(--solo-bg-soft);
  color: var(--solo-text-secondary);
  font-size: 12.5px;
  cursor: pointer;
  transition: border-color 0.15s ease, background-color 0.15s ease;
}
.firm-code-chip:hover {
  border-color: var(--solo-primary);
  background: var(--solo-bg-blue-soft);
}
.firm-code-label {
  color: var(--solo-text-muted);
}
.firm-code-value {
  color: var(--solo-primary);
  font-family: 'Inter', ui-monospace, SFMono-Regular, Menlo, monospace;
  font-weight: 600;
  letter-spacing: 0.02em;
}
.firm-code-copy {
  font-size: 13px;
  color: var(--solo-text-muted);
}
.firm-month-select {
  width: 136px;
}
.firm-back-btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 30px;
  padding: 0 10px;
  border: 1px solid transparent;
  border-radius: 8px;
  background: transparent;
  color: var(--solo-text-secondary);
  font-size: 13px;
  cursor: pointer;
  transition: background-color 0.15s ease, color 0.15s ease;
}
.firm-back-btn:hover {
  background: var(--solo-bg-soft);
  color: var(--solo-text-primary);
}

/* ── 主体容器 ── */
.firm-main {
  flex: 1;
  width: 100%;
  max-width: 1280px;
  margin: 0 auto;
  padding: 28px 28px 56px;
  box-sizing: border-box;
}

/* ── 页头 ── */
.firm-page-head {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 20px;
}
.firm-page-title {
  margin: 0;
  font-size: 22px;
  font-weight: 680;
  line-height: 1.3;
  color: var(--solo-text-primary);
  letter-spacing: -0.01em;
}
.firm-page-sub {
  margin: 6px 0 0;
  font-size: 13px;
  color: var(--solo-text-secondary);
}
.firm-page-actions {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-shrink: 0;
}

/* ── 4 张 KPI 筛选卡（Quiet Operations） ── */
.firm-kpi-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 14px;
  margin-bottom: 20px;
}
.firm-kpi-card {
  position: relative;
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 6px;
  padding: 16px 18px;
  border-radius: 8px;
  border: 1px solid var(--solo-border);
  background: var(--solo-bg-card);
  text-align: left;
  cursor: pointer;
  transition: border-color 0.15s ease, background-color 0.15s ease, box-shadow 0.15s ease;
}
.firm-kpi-card:hover {
  border-color: #b8c6dc;
  box-shadow: 0 2px 8px rgba(15, 23, 42, 0.04);
}
.firm-kpi-card.active {
  border-color: var(--solo-primary);
  background: var(--solo-bg-blue-soft);
}
.kpi-head {
  display: inline-flex;
  align-items: center;
  gap: 7px;
}
.kpi-dot {
  width: 7px;
  height: 7px;
  border-radius: 999px;
}
.kpi-dot.is-neutral {
  background: var(--solo-text-muted);
}
.kpi-dot.is-primary {
  background: var(--solo-primary);
}
.kpi-dot.is-warning {
  background: var(--solo-warning, #a05c10);
}
.kpi-dot.is-success {
  background: var(--solo-income, #0f7354);
}
.kpi-label {
  font-size: 12.5px;
  font-weight: 500;
  color: var(--solo-text-secondary);
}
.kpi-value {
  font-family: 'Inter', -apple-system, BlinkMacSystemFont, sans-serif;
  font-size: 28px;
  line-height: 1.15;
  font-weight: 700;
  color: var(--solo-text-primary);
  font-variant-numeric: tabular-nums;
}
.firm-kpi-card.is-pending .kpi-value {
  color: var(--solo-primary);
}
.firm-kpi-card.is-warn .kpi-value {
  color: var(--solo-warning, #a05c10);
}
.firm-kpi-card.is-closed .kpi-value {
  color: var(--solo-income, #0f7354);
}
.kpi-foot {
  font-size: 12px;
  color: var(--solo-text-muted);
}
.kpi-progress-row {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  margin-top: 2px;
}
.kpi-progress-track {
  flex: 1;
  height: 4px;
  border-radius: 999px;
  background: var(--solo-bg-soft);
  overflow: hidden;
}
.kpi-progress-fill {
  height: 100%;
  border-radius: 999px;
  background: var(--solo-income, #0f7354);
  transition: width 0.25s ease;
}
.kpi-progress-num {
  font-size: 11.5px;
  font-weight: 600;
  color: var(--solo-text-muted);
  font-variant-numeric: tabular-nums;
}

/* ── 统一内容面板 ── */
.firm-surface {
  border-radius: 12px;
  border: 1px solid var(--solo-border);
  background: var(--solo-bg-card);
  overflow: hidden;
}
.surface-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  padding: 12px 18px;
  border-bottom: 1px solid var(--solo-border);
  background: #fafbfc;
}
.surface-toolbar-left,
.surface-toolbar-right {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.search-prefix-icon {
  color: var(--solo-text-muted);
  font-size: 14px;
}
.surface-count {
  font-size: 12px;
  color: var(--solo-text-muted);
  font-variant-numeric: tabular-nums;
}

/* ── 零客户双路径引导 ── */
.firm-empty-onboarding {
  padding: 40px 28px 44px;
  max-width: 760px;
  margin: 0 auto;
}
.empty-onboarding-head {
  text-align: center;
  margin-bottom: 24px;
}
.empty-onboarding-head h2 {
  margin: 0;
  font-size: 17px;
  font-weight: 650;
  color: var(--solo-text-primary);
}
.empty-onboarding-head p {
  margin: 6px 0 0;
  font-size: 13px;
  color: var(--solo-text-secondary);
}
.empty-path-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 16px;
}
.empty-path-card {
  position: relative;
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 12px;
  padding: 20px;
  border-radius: 10px;
  border: 1px solid var(--solo-border);
  background: var(--solo-bg-card);
  text-align: left;
  cursor: pointer;
  transition: border-color 0.16s ease, background-color 0.16s ease, box-shadow 0.16s ease;
}
.empty-path-card:hover {
  border-color: var(--solo-primary);
  background: var(--solo-bg-blue-soft);
  box-shadow: 0 4px 12px rgba(23, 71, 176, 0.06);
}
.empty-path-card.is-primary {
  border-color: rgba(23, 71, 176, 0.35);
}
.path-badge {
  display: inline-flex;
  align-items: center;
  height: 20px;
  padding: 0 7px;
  border-radius: 4px;
  font-size: 11px;
  font-weight: 600;
  background: var(--solo-bg-blue-soft);
  color: var(--solo-primary);
}
.path-badge.is-soft {
  background: var(--solo-bg-soft);
  color: var(--solo-text-secondary);
}
.path-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 38px;
  height: 38px;
  border-radius: 8px;
  background: var(--solo-bg-soft);
  color: var(--solo-primary);
  font-size: 19px;
}
.path-copy {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.path-copy strong {
  font-size: 14.5px;
  font-weight: 650;
  color: var(--solo-text-primary);
}
.path-copy span {
  font-size: 12.5px;
  line-height: 1.55;
  color: var(--solo-text-secondary);
}
.path-copy code {
  padding: 1px 5px;
  border-radius: 4px;
  background: var(--solo-bg-soft);
  color: var(--solo-primary);
  font-family: 'Inter', ui-monospace, SFMono-Regular, Menlo, monospace;
  font-weight: 600;
}
.path-cta {
  margin-top: auto;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 13px;
  font-weight: 600;
  color: var(--solo-primary);
}

.empty-filtered-box {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 10px;
  padding: 56px 24px;
  color: var(--solo-text-muted);
  font-size: 13.5px;
}
.empty-filtered-box p {
  margin: 0;
}
.empty-filtered-icon {
  font-size: 28px;
  opacity: 0.65;
}

/* ── 数据表格 ── */
.table-scroll {
  overflow-x: auto;
}
.firm-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 13.5px;
}
.firm-table th,
.firm-table td {
  padding: 13px 18px;
  text-align: left;
  border-bottom: 1px solid #eef1f5;
  vertical-align: middle;
}
.firm-table th {
  font-size: 12px;
  font-weight: 600;
  color: var(--solo-text-muted);
  background: #fafbfc;
  white-space: nowrap;
}
.firm-table tbody tr {
  transition: background-color 0.12s ease;
}
.firm-table tbody tr:hover {
  background: #f9fafc;
}
.firm-table tbody tr:last-child td {
  border-bottom: none;
}
.col-actions {
  text-align: right !important;
  white-space: nowrap;
}
.client-name-cell {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.client-name {
  font-weight: 600;
  color: var(--solo-text-primary);
}
.client-tags {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
}
.mini-chip {
  display: inline-flex;
  align-items: center;
  height: 20px;
  padding: 0 6px;
  border-radius: 4px;
  font-size: 11.5px;
  background: var(--solo-bg-soft);
  color: var(--solo-text-secondary);
}
.mini-chip.is-primary {
  background: var(--solo-bg-blue-soft);
  color: var(--solo-primary);
}
.mini-chip.is-warn {
  background: #fef5e7;
  color: var(--solo-warning, #a05c10);
}
.status-cell {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
.status-badge {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 24px;
  padding: 0 9px;
  border-radius: 4px;
  font-size: 12px;
  font-weight: 500;
  white-space: nowrap;
}
.status-dot {
  width: 6px;
  height: 6px;
  border-radius: 999px;
  background: currentColor;
}
.status-badge.is-closed {
  background: #eaf6f1;
  color: var(--solo-income, #0f7354);
}
.status-badge.is-pending {
  background: var(--solo-bg-blue-soft);
  color: var(--solo-primary);
}
.status-badge.is-returned {
  background: #fef5e7;
  color: var(--solo-warning, #a05c10);
}
.status-badge.is-idle {
  background: var(--solo-bg-soft);
  color: var(--solo-text-secondary);
}
.note-icon {
  color: var(--solo-text-muted);
  cursor: pointer;
}
.cell-secondary {
  color: var(--solo-text-secondary);
}
.tabular-num {
  font-variant-numeric: tabular-nums;
}

.member-cell {
  display: flex;
  align-items: center;
  gap: 10px;
}
.member-avatar {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  border-radius: 8px;
  background: var(--solo-bg-soft);
  color: var(--solo-text-secondary);
  font-size: 12.5px;
  font-weight: 650;
  flex-shrink: 0;
}
.member-avatar.is-admin {
  background: var(--solo-bg-blue-soft);
  color: var(--solo-primary);
}

/* ── 未开通机构引导 ── */
.firm-onboarding-wrap {
  max-width: 540px;
  margin: 40px auto;
}
.firm-onboarding-card {
  padding: 28px;
  border-radius: 12px;
  border: 1px solid var(--solo-border);
  background: var(--solo-bg-card);
}
.firm-onboarding-head {
  display: flex;
  gap: 14px;
  align-items: flex-start;
}
.firm-onboarding-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 42px;
  height: 42px;
  border-radius: 10px;
  background: var(--solo-bg-blue-soft);
  color: var(--solo-primary);
  font-size: 22px;
  flex-shrink: 0;
}
.firm-onboarding-head h1 {
  margin: 0;
  font-size: 19px;
  font-weight: 680;
  color: var(--solo-text-primary);
}
.firm-onboarding-head p {
  margin: 6px 0 0;
  font-size: 13px;
  line-height: 1.6;
  color: var(--solo-text-secondary);
}
.firm-onboarding-pillars {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin: 18px 0 22px;
  padding: 14px 16px;
  border-radius: 8px;
  background: var(--solo-bg-soft);
}
.pillar-item {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12.5px;
  color: var(--solo-text-secondary);
}
.pillar-item i {
  color: var(--solo-primary);
  font-size: 15px;
}

.legal-consent-note {
  margin: 4px 0 0;
  font-size: 12px;
  line-height: 1.6;
  color: var(--solo-text-muted);
}
.legal-consent-note a {
  color: var(--solo-primary);
  text-decoration: none;
}
.legal-consent-note a:hover {
  text-decoration: underline;
}

/* ── 弹窗辅助样式 ── */
.claim-url-box {
  padding: 10px 12px;
  border-radius: 8px;
  background: var(--solo-bg-soft);
  border: 1px solid var(--solo-border);
  word-break: break-all;
  font-size: 12.5px;
}
.big-bind-code {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 14px 16px;
  border-radius: 8px;
  border: 1px dashed var(--solo-primary);
  background: var(--solo-bg-blue-soft);
  font-size: 20px;
  font-weight: 700;
  font-family: 'Inter', ui-monospace, SFMono-Regular, Menlo, monospace;
  color: var(--solo-primary);
}

@media (max-width: 960px) {
  .firm-topbar-inner {
    height: auto;
    min-height: 56px;
    padding: 10px 16px;
    flex-wrap: wrap;
  }
  .firm-nav {
    margin-left: 0;
  }
  .firm-main {
    padding: 20px 16px 40px;
  }
  .firm-page-head {
    flex-direction: column;
    align-items: flex-start;
  }
  .firm-kpi-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .empty-path-grid {
    grid-template-columns: 1fr;
  }
}
</style>
