<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { computed, h, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import {
  NAlert,
  NButton,
  NCard,
  NCheckbox,
  NDataTable,
  NForm,
  NFormItem,
  NInput,
  NInputNumber,
  NModal,
  NSelect,
  NText,
  useDialog,
  useMessage,
  type DataTableColumns,
} from 'naive-ui'
import { createMcpToken, listMcpTokens, revokeMcpToken } from '@/api/mcpTokens'
import type { McpTokenItem } from '@/api/mcpTokens'
import { useAuthStore } from '@/stores/auth'
import { SoloEmpty, SoloStatusBadge } from '@/components/ui'

const router = useRouter()
const message = useMessage()
const dialog = useDialog()
const authStore = useAuthStore()

const origin = window.location.origin

const tokens = ref<McpTokenItem[]>([])
const loading = ref(false)

// ── 筛选状态：默认聚焦当前公司 + 隐藏已吊销 ──
const scopeFilter = ref<'current' | 'all'>('current')
const showRevoked = ref(false)
const configExpanded = ref(false)

// ── 新建令牌 ──
const createVisible = ref(false)
const creating = ref(false)
const newName = ref('')
const expiresDays = ref(365)
const scopeRead = ref(true)
const scopeWrite = ref(false)

const createdVisible = ref(false)
const createdToken = ref('')
const createdNotice = ref('')

const scopeOptions = computed(() => {
  const scopes = []
  if (scopeRead.value) scopes.push('read')
  if (scopeWrite.value) scopes.push('write:draft')
  return scopes.join(',')
})

// 公司名映射：优先用后端返回的 companyName，兜底从 authStore.companies 取
const companyNameMap = computed(() => {
  const map = new Map<string, string>()
  for (const company of authStore.companies ?? []) {
    map.set(company.company_id, company.name)
  }
  return map
})

const currentCompanyName = computed(() => {
  const id = authStore.currentCompanyId
  if (!id) return ''
  return companyNameMap.value.get(id) || ''
})

// 仅列出有签发权限（owner / accountant）的公司，避免选到 viewer 公司后签发报 403
const companyOptions = computed(() =>
  (authStore.companies ?? [])
    .filter((company: any) => !company.role || company.role === 'owner' || company.role === 'accountant')
    .map((company: any) => ({ label: company.name, value: company.company_id })),
)
const selectedCompanyId = ref<string | null>(null)

function resolveCompanyName(row: McpTokenItem): string {
  return row.companyName || companyNameMap.value.get(row.companyId) || row.companyId || '—'
}

function isRevoked(row: McpTokenItem): boolean {
  return Boolean(row.revokedAt)
}

function isExpired(row: McpTokenItem): boolean {
  return !row.revokedAt && Boolean(row.expiresAt && new Date(row.expiresAt).getTime() < Date.now())
}

// ── 按公司作用域 & 吊销状态筛选 ──
const currentCompanyTokens = computed(() => {
  const cid = authStore.currentCompanyId
  if (!cid) return tokens.value
  return tokens.value.filter((t) => t.companyId === cid)
})

const scopedTokens = computed(() =>
  scopeFilter.value === 'current' ? currentCompanyTokens.value : tokens.value,
)

const currentActiveCount = computed(() => currentCompanyTokens.value.filter((t) => !isRevoked(t)).length)
const allActiveCount = computed(() => tokens.value.filter((t) => !isRevoked(t)).length)
const scopedRevokedCount = computed(() => scopedTokens.value.filter((t) => isRevoked(t)).length)

const visibleTokens = computed(() => {
  if (showRevoked.value) return scopedTokens.value
  return scopedTokens.value.filter((t) => !isRevoked(t))
})

function scopeLabel(scopes: string): string {
  const parts = scopes.split(',').map((s) => s.trim())
  return parts.includes('write:draft') ? '读写草稿' : '只读'
}

function tokenStatus(row: McpTokenItem): { label: string; tone: 'success' | 'danger' | 'warning' } {
  if (isRevoked(row)) return { label: '已吊销', tone: 'danger' }
  if (isExpired(row)) return { label: '已过期', tone: 'warning' }
  return { label: '有效', tone: 'success' }
}

function formatTime(iso: string | null): string {
  if (!iso) return '—'
  const d = new Date(iso)
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`
}

function formatDate(iso: string | null): string {
  if (!iso) return '永不过期'
  const d = new Date(iso)
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`
}

const columns = computed<DataTableColumns<McpTokenItem>>(() => [
  {
    title: '名称',
    key: 'name',
    minWidth: 130,
    ellipsis: { tooltip: true },
    render: (row) => h('span', { class: isRevoked(row) ? 'token-name muted' : 'token-name' }, row.name),
  },
  {
    title: '绑定公司',
    key: 'companyId',
    minWidth: 160,
    ellipsis: { tooltip: true },
    render: (row) => {
      const name = resolveCompanyName(row)
      const isCurrent = scopeFilter.value === 'all' && row.companyId === authStore.currentCompanyId
      return h('span', { class: 'company-cell' }, [
        h('span', { class: 'company-cell-name' }, name),
        isCurrent ? h('span', { class: 'company-current-chip' }, '当前') : null,
      ])
    },
  },
  {
    title: '权限',
    key: 'scopes',
    width: 96,
    render: (row) =>
      h(
        SoloStatusBadge,
        { tone: row.scopes.includes('write:draft') ? 'warning' : 'neutral', dot: false, size: 'small' },
        { default: () => scopeLabel(row.scopes) },
      ),
  },
  {
    title: '状态',
    key: 'status',
    width: 84,
    render: (row) => {
      const status = tokenStatus(row)
      return h(SoloStatusBadge, { tone: status.tone, size: 'small' }, { default: () => status.label })
    },
  },
  {
    title: '到期时间',
    key: 'expiresAt',
    width: 110,
    render: (row) => h('span', { class: 'mono-date' }, formatDate(row.expiresAt)),
  },
  {
    title: '最近使用',
    key: 'lastUsedAt',
    width: 136,
    render: (row) => h('span', { class: 'mono-date' }, formatTime(row.lastUsedAt)),
  },
  {
    title: '操作',
    key: 'actions',
    width: 72,
    align: 'right',
    render: (row) =>
      row.revokedAt
        ? h(NText, { depth: 3 }, { default: () => '—' })
        : h(
            NButton,
            {
              size: 'small',
              text: true,
              type: 'error',
              class: 'revoke-btn',
              onClick: () => confirmRevoke(row),
            },
            { default: () => '吊销' },
          ),
  },
])

async function fetchTokens() {
  loading.value = true
  try {
    const res = await listMcpTokens()
    tokens.value = res.tokens
    // 尚无有效令牌时自动展开配置示例，方便首次接入
    if (allActiveCount.value === 0) {
      configExpanded.value = true
    }
  } catch {
    message.error('加载令牌列表失败')
  } finally {
    loading.value = false
  }
}

function openCreate() {
  newName.value = ''
  scopeRead.value = true
  scopeWrite.value = false
  expiresDays.value = 365
  const allowedIds = new Set(companyOptions.value.map((o) => o.value))
  selectedCompanyId.value =
    authStore.currentCompanyId && allowedIds.has(authStore.currentCompanyId)
      ? authStore.currentCompanyId
      : (companyOptions.value[0]?.value ?? null)
  createVisible.value = true
}

async function handleCreate() {
  if (!newName.value.trim()) {
    message.warning('请填写令牌名称')
    return
  }
  if (!scopeRead.value && !scopeWrite.value) {
    message.warning('请至少选择一种权限')
    return
  }
  creating.value = true
  try {
    const res = await createMcpToken({
      name: newName.value.trim(),
      scopes: scopeOptions.value || 'read',
      company_id: selectedCompanyId.value || undefined,
      expires_days: expiresDays.value,
    })
    createdToken.value = res.token
    createdNotice.value = res.notice
    createVisible.value = false
    createdVisible.value = true
    // 若签发给了非当前公司，自动切到「全部公司」避免用户以为没创建成功
    if (selectedCompanyId.value && selectedCompanyId.value !== authStore.currentCompanyId) {
      scopeFilter.value = 'all'
    }
    await fetchTokens()
  } catch (err: any) {
    const detail = err?.response?.data?.detail
    message.error(typeof detail === 'string' ? detail : detail?.message || '签发失败')
  } finally {
    creating.value = false
  }
}

const configExample = computed(() => `{
  "mcpServers": {
    "solobooks": {
      "url": "${origin}/mcp",
      "headers": { "Authorization": "Bearer <你的令牌>" }
    }
  }
}`)

const createdConfig = computed(() => `{
  "mcpServers": {
    "solobooks": {
      "url": "${origin}/mcp",
      "headers": { "Authorization": "Bearer ${createdToken.value}" }
    }
  }
}`)

async function writeClipboard(text: string, successMsg: string) {
  try {
    await navigator.clipboard.writeText(text)
    message.success(successMsg)
  } catch {
    message.warning('复制失败，请手动选中复制')
  }
}

const copyToken = () => writeClipboard(createdToken.value, '令牌已复制到剪贴板')
const copyConfigExample = () => writeClipboard(configExample.value, '配置示例已复制，替换 <你的令牌> 后即可使用')
const copyCreatedConfig = () => writeClipboard(createdConfig.value, '完整配置已复制，粘贴到客户端的 mcpServers 中即可')

function confirmRevoke(row: McpTokenItem) {
  dialog.warning({
    title: '吊销令牌',
    content: `确定吊销「${row.name}」（绑定公司：${resolveCompanyName(row)}）？使用该令牌的 AI 客户端将立即失去访问权限。`,
    positiveText: '吊销',
    negativeText: '取消',
    onPositiveClick: async () => {
      try {
        await revokeMcpToken(row.id)
        message.success('已吊销')
        await fetchTokens()
      } catch {
        message.error('吊销失败')
      }
    },
  })
}

onMounted(fetchTokens)
</script>

<template>
  <div class="mcp-tokens-page">
    <div class="page-header">
      <div class="page-header-left">
        <h2>AI 连接（MCP）</h2>
        <p class="page-subtitle">
          签发个人访问令牌接入 Claude Desktop、WorkBuddy、Cursor 等 AI 客户端；即使授予「读写草稿」，所有入账仍需在产品内确认。
        </p>
      </div>
      <div class="page-header-actions">
        <NButton size="small" secondary @click="router.push('/ai-connect')">
          <template #icon><i class="ri-book-read-line" /></template>
          接入指南
        </NButton>
        <NButton type="primary" size="small" @click="openCreate">
          <template #icon><i class="ri-add-line" /></template>
          新建令牌
        </NButton>
      </div>
    </div>

    <!-- 主列表卡片 -->
    <NCard :bordered="false" class="mcp-card mb-4">
      <div class="toolbar">
        <div class="scope-tabs" role="tablist" aria-label="令牌公司范围">
          <button
            type="button"
            role="tab"
            class="scope-tab"
            :class="{ active: scopeFilter === 'current' }"
            :aria-selected="scopeFilter === 'current'"
            @click="scopeFilter = 'current'"
          >
            仅当前公司
            <span class="tab-count">{{ currentActiveCount }}</span>
          </button>
          <button
            type="button"
            role="tab"
            class="scope-tab"
            :class="{ active: scopeFilter === 'all' }"
            :aria-selected="scopeFilter === 'all'"
            @click="scopeFilter = 'all'"
          >
            全部公司
            <span class="tab-count">{{ allActiveCount }}</span>
          </button>
        </div>

        <div class="toolbar-right">
          <span v-if="scopeFilter === 'current' && currentCompanyName" class="current-company-hint">
            当前：{{ currentCompanyName }}
          </span>
          <NCheckbox v-model:checked="showRevoked" size="small">
            显示已吊销<template v-if="scopedRevokedCount > 0">（{{ scopedRevokedCount }}）</template>
          </NCheckbox>
        </div>
      </div>

      <NDataTable
        :columns="columns"
        :data="visibleTokens"
        :loading="loading"
        :bordered="false"
        size="small"
        :scroll-x="760"
      >
        <template #empty>
          <SoloEmpty
            v-if="scopeFilter === 'current' && currentActiveCount === 0 && allActiveCount > 0"
            variant="hint"
            title="当前公司暂无有效令牌"
            :description="`你在其他公司下有 ${allActiveCount} 个有效令牌，可切换查看或为当前公司新建令牌。`"
          >
            <template #actions>
              <NButton size="small" secondary @click="scopeFilter = 'all'">查看全部公司</NButton>
              <NButton size="small" type="primary" @click="openCreate">为当前公司新建</NButton>
            </template>
          </SoloEmpty>
          <SoloEmpty
            v-else-if="scopedRevokedCount > 0 && !showRevoked"
            variant="hint"
            title="暂无有效令牌"
            :description="`当前范围下有 ${scopedRevokedCount} 条已吊销的历史记录。`"
          >
            <template #actions>
              <NButton size="small" secondary @click="showRevoked = true">显示已吊销</NButton>
              <NButton size="small" type="primary" @click="openCreate">新建令牌</NButton>
            </template>
          </SoloEmpty>
          <SoloEmpty
            v-else
            variant="hint"
            title="还没有创建令牌"
            description="点右上角「新建令牌」签发一个，AI 客户端即可安全查账。"
          />
        </template>
      </NDataTable>
    </NCard>

    <!-- 紧凑可折叠：客户端快速配置 -->
    <NCard :bordered="false" class="mcp-card config-card">
      <div class="config-head" @click="configExpanded = !configExpanded">
        <div class="config-head-left">
          <i class="ri-terminal-box-line config-icon" />
          <span class="config-title">客户端快速配置（MCP JSON）</span>
          <span class="config-sub">支持 WorkBuddy / Claude / 通义千问·百炼 / Cursor / CLI</span>
        </div>
        <div class="config-head-actions" @click.stop>
          <NButton size="tiny" quaternary @click="copyConfigExample">
            <template #icon><i class="ri-file-copy-line" /></template>
            复制配置
          </NButton>
          <NButton text size="small" class="config-toggle-btn" @click="configExpanded = !configExpanded">
            {{ configExpanded ? '收起' : '展开示例' }}
            <i :class="configExpanded ? 'ri-arrow-up-s-line' : 'ri-arrow-down-s-line'" />
          </NButton>
        </div>
      </div>

      <div v-if="configExpanded" class="config-body">
        <pre>{{ configExample }}</pre>
        <div class="config-foot">
          <span>不知道配置文件在哪？查看各客户端路径高亮与分步教程：</span>
          <router-link class="guide-link" to="/ai-connect">
            打开完整接入指南 <i class="ri-arrow-right-line" />
          </router-link>
        </div>
      </div>
    </NCard>

    <!-- 新建令牌弹窗 -->
    <NModal v-model:show="createVisible" preset="card" title="新建 MCP 令牌" style="max-width: 440px">
      <NForm label-placement="top">
        <NFormItem label="令牌名称">
          <NInput v-model:value="newName" placeholder="如：我的 Claude Desktop" maxlength="128" />
        </NFormItem>
        <NFormItem label="绑定公司">
          <div class="company-select-wrap">
            <NSelect v-model:value="selectedCompanyId" :options="companyOptions" placeholder="选择公司" />
            <span class="field-hint">令牌仅可访问所选公司的账套数据，切换公司需另行签发。</span>
          </div>
        </NFormItem>
        <NFormItem label="权限">
          <div class="scope-options">
            <NCheckbox v-model:checked="scopeRead" :disabled="true">只读（必选）</NCheckbox>
            <NCheckbox v-model:checked="scopeWrite">读写草稿（AI 可起草待确认凭证）</NCheckbox>
          </div>
        </NFormItem>
        <NFormItem label="有效期（天）">
          <NInputNumber v-model:value="expiresDays" :min="1" :max="3650" style="width: 100%" />
        </NFormItem>
      </NForm>
      <template #footer>
        <div class="modal-footer">
          <NButton :disabled="creating" @click="createVisible = false">取消</NButton>
          <NButton type="primary" :loading="creating" @click="handleCreate">签发令牌</NButton>
        </div>
      </template>
    </NModal>

    <!-- 签发成功弹窗 -->
    <NModal v-model:show="createdVisible" preset="card" title="令牌已签发" style="max-width: 560px">
      <NAlert type="warning" :show-icon="true" class="mb-3">{{ createdNotice }}</NAlert>

      <div class="created-section">
        <div class="created-section-header">
          <h4>令牌</h4>
          <NButton size="tiny" quaternary @click="copyToken">
            <template #icon><i class="ri-file-copy-line" /></template>
            复制令牌
          </NButton>
        </div>
        <pre class="token-display">{{ createdToken }}</pre>
      </div>

      <div class="created-section">
        <div class="created-section-header">
          <h4>客户端配置（已填入令牌）</h4>
          <NButton size="tiny" type="primary" @click="copyCreatedConfig">
            <template #icon><i class="ri-file-copy-line" /></template>
            复制完整配置
          </NButton>
        </div>
        <pre class="token-display">{{ createdConfig }}</pre>
        <p class="created-hint">粘贴到 Claude Desktop / WorkBuddy / Cursor 等客户端配置文件的 mcpServers 中，重启客户端即可使用。</p>
      </div>

      <template #footer>
        <div class="modal-footer">
          <NButton @click="createdVisible = false">完成</NButton>
        </div>
      </template>
    </NModal>
  </div>
</template>

<style scoped>
.mcp-tokens-page {
  width: 100%;
  padding-bottom: 36px;
}

.page-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 18px;
}

.page-header-left {
  min-width: 0;
}

.page-header h2 {
  margin: 0;
  font-size: 20px;
  font-weight: 700;
  color: var(--solo-text-primary);
}

.page-subtitle {
  margin: 5px 0 0;
  font-size: 13px;
  line-height: 1.55;
  color: var(--solo-text-muted);
}

.page-header-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}

.mb-3 {
  margin-bottom: 12px;
}

.mb-4 {
  margin-bottom: 16px;
}

.mcp-card {
  border-radius: var(--solo-radius-lg);
  border: 1px solid var(--solo-border);
  background: var(--solo-bg-card);
}

.toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px 16px;
  margin-bottom: 14px;
}

.scope-tabs {
  display: inline-flex;
  align-items: center;
  padding: 3px;
  border-radius: var(--solo-radius);
  background: var(--solo-bg-soft);
  gap: 2px;
}

.scope-tab {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 5px 12px;
  border: none;
  border-radius: 6px;
  background: transparent;
  color: var(--solo-text-secondary);
  font-size: 12.5px;
  font-weight: 500;
  cursor: pointer;
  transition: all 0.15s ease;
}

.scope-tab:hover {
  color: var(--solo-text-primary);
}

.scope-tab.active {
  background: var(--solo-bg-card);
  color: var(--solo-primary);
  font-weight: 600;
  box-shadow: 0 1px 2px rgba(15, 23, 42, 0.06);
}

.tab-count {
  font-size: 11px;
  font-variant-numeric: tabular-nums;
  padding: 0 5px;
  border-radius: 999px;
  background: var(--solo-bg-soft);
  color: var(--solo-text-muted);
}

.scope-tab.active .tab-count {
  background: var(--solo-bg-blue-soft, #edf3ff);
  color: var(--solo-primary);
}

.toolbar-right {
  display: flex;
  align-items: center;
  gap: 14px;
}

.current-company-hint {
  font-size: 12px;
  color: var(--solo-text-muted);
  max-width: 220px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

:deep(.token-name) {
  font-weight: 550;
  color: var(--solo-text-primary);
}

:deep(.token-name.muted) {
  color: var(--solo-text-muted);
  text-decoration: line-through;
}

:deep(.company-cell) {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  max-width: 100%;
}

:deep(.company-cell-name) {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

:deep(.company-current-chip) {
  flex-shrink: 0;
  padding: 0 5px;
  border-radius: 4px;
  background: var(--solo-bg-blue-soft, #edf3ff);
  color: var(--solo-primary);
  font-size: 10.5px;
  line-height: 17px;
  font-weight: 600;
}

:deep(.mono-date) {
  font-variant-numeric: tabular-nums;
  font-size: 12.5px;
  color: var(--solo-text-secondary);
}

:deep(.revoke-btn) {
  padding: 0;
}

/* ── 紧凑可折叠配置卡 ── */
.config-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  cursor: pointer;
  user-select: none;
}

.config-head-left {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  min-width: 0;
}

.config-icon {
  font-size: 16px;
  color: var(--solo-primary);
}

.config-title {
  font-size: 13.5px;
  font-weight: 650;
  color: var(--solo-text-primary);
}

.config-sub {
  font-size: 12px;
  color: var(--solo-text-muted);
}

.config-head-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}

.config-toggle-btn {
  font-size: 12.5px;
  color: var(--solo-primary);
}

.config-body {
  margin-top: 12px;
  padding-top: 12px;
  border-top: 1px solid var(--solo-border-light);
}

.config-body pre {
  margin: 0;
  padding: 12px 14px;
  border-radius: var(--solo-radius);
  background: var(--solo-bg-soft);
  font-size: 12px;
  line-height: 1.6;
  white-space: pre-wrap;
  word-break: break-all;
}

.config-foot {
  margin-top: 10px;
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  font-size: 12px;
  color: var(--solo-text-muted);
}

.guide-link {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  font-size: 12px;
  font-weight: 550;
  color: var(--solo-primary);
  text-decoration: none;
}

.guide-link:hover {
  text-decoration: underline;
}

.company-select-wrap {
  width: 100%;
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.field-hint {
  font-size: 12px;
  color: var(--solo-text-muted);
  line-height: 1.45;
}

.scope-options {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.token-display {
  margin: 0;
  padding: 12px;
  border-radius: var(--solo-radius);
  background: var(--solo-bg-soft);
  font-size: 12.5px;
  word-break: break-all;
  white-space: pre-wrap;
  user-select: all;
}

.created-section {
  margin-bottom: 16px;
}

.created-section-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 8px;
}

.created-section-header h4 {
  margin: 0;
  font-size: 13.5px;
  font-weight: 600;
}

.created-hint {
  margin: 8px 0 0;
  font-size: 12px;
  color: var(--solo-text-muted);
  line-height: 1.6;
}

.modal-footer {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}

@media (max-width: 768px) {
  .page-header {
    flex-direction: column;
  }
  .config-head {
    flex-direction: column;
    align-items: flex-start;
  }
}
</style>
