<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import {
  NAlert,
  NButton,
  NCard,
  NForm,
  NFormItem,
  NInput,
  NModal,
  NPopconfirm,
  NSelect,
  NSpace,
  NSpin,
  NSwitch,
  NTag,
  useMessage,
} from 'naive-ui'
import { useAuthStore } from '@/stores/auth'
import { updateCompany } from '@/api/auth'
import {
  createCompanyInvitation,
  fetchCompanyInvitations,
  fetchCompanyMembers,
  leaveCompany,
  removeCompanyMember,
  revokeCompanyInvitation,
  updateCompanyMember,
  type CompanyInvitationItem,
  type CompanyMemberItem,
} from '@/api/members'
import {
  ROLE_DESCRIPTIONS,
  ROLE_LABELS,
  ROLE_TAG_TYPES,
  type CompanyRole,
  type PostingPolicy,
} from '@/utils/permissions'

const message = useMessage()
const router = useRouter()
const authStore = useAuthStore()

const loading = ref(false)
const members = ref<CompanyMemberItem[]>([])
const invitations = ref<CompanyInvitationItem[]>([])
const postingPolicy = ref<PostingPolicy>('owner_self_post')
const policySaving = ref(false)
const busyUserId = ref<string | null>(null)
const busyInviteId = ref<string | null>(null)
const leaving = ref(false)

const companyId = computed(() => authStore.currentCompanyId || '')
const companyName = computed(() => authStore.currentCompany?.name || '当前企业')
const isOwner = computed(() => authStore.canManageMembers)

const roleOptions: Array<{ label: string; value: Exclude<CompanyRole, 'owner'> }> = [
  { label: '会计（全套做账、过账与结账）', value: 'accountant' },
  { label: '制单员（录单、上传发票与认领流水）', value: 'preparer' },
  { label: '只读查看（合伙人/审计查看与导出）', value: 'viewer' },
]

const inviteRoleShortOptions: Array<{ label: string; value: Exclude<CompanyRole, 'owner'> }> = [
  { label: '会计', value: 'accountant' },
  { label: '制单员', value: 'preparer' },
  { label: '只读查看', value: 'viewer' },
]

const INVITE_STATUS_LABELS: Record<CompanyInvitationItem['status'], string> = {
  pending: '待接受',
  accepted: '已加入',
  revoked: '已撤销',
  expired: '已过期',
}

const INVITE_STATUS_TYPES: Record<
  CompanyInvitationItem['status'],
  'info' | 'success' | 'warning' | 'default'
> = {
  pending: 'info',
  accepted: 'success',
  revoked: 'default',
  expired: 'warning',
}

function apiErrorMessage(err: unknown, fallback: string): string {
  const detail = (err as { response?: { data?: { detail?: unknown } } } | undefined)?.response?.data?.detail
  if (typeof detail === 'string' && detail) return detail
  if (detail && typeof detail === 'object' && 'message' in detail) {
    return String((detail as { message?: string }).message || fallback)
  }
  return fallback
}

async function loadData() {
  if (!companyId.value) return
  loading.value = true
  try {
    const memberResp = await fetchCompanyMembers(companyId.value)
    members.value = memberResp.members
    postingPolicy.value = memberResp.postingPolicy || 'owner_self_post'
    if (isOwner.value) {
      const invResp = await fetchCompanyInvitations(companyId.value)
      invitations.value = invResp.invitations
    } else {
      invitations.value = []
    }
  } catch (err) {
    message.error(apiErrorMessage(err, '加载成员信息失败'))
  } finally {
    loading.value = false
  }
}

onMounted(loadData)
watch(companyId, loadData)

// ── 凭证双人复核开关 ──
async function handleToggleMakerChecker(enabled: boolean) {
  if (!companyId.value || !isOwner.value) return
  const target: PostingPolicy = enabled ? 'maker_checker' : 'owner_self_post'
  policySaving.value = true
  try {
    await updateCompany(companyId.value, { postingPolicy: target })
    postingPolicy.value = target
    await authStore.fetchProfile()
    message.success(enabled ? '已开启凭证双人复核（制单与审核分离）' : '已切换为单人直接过账')
  } catch (err) {
    message.error(apiErrorMessage(err, '更新复核策略失败'))
  } finally {
    policySaving.value = false
  }
}

// ── 邀请成员 ──
const inviteModalVisible = ref(false)
const inviteForm = ref<{
  role: Exclude<CompanyRole, 'owner'>
  inviteePhone: string
  note: string
}>({
  role: 'accountant',
  inviteePhone: '',
  note: '',
})
const inviteCreating = ref(false)
const generatedInviteUrl = ref('')

function openInviteModal() {
  inviteForm.value = { role: 'accountant', inviteePhone: '', note: '' }
  generatedInviteUrl.value = ''
  inviteModalVisible.value = true
}

async function handleCreateInvite() {
  if (!companyId.value) return
  const phone = inviteForm.value.inviteePhone.trim()
  if (phone && !/^1\d{10}$/.test(phone)) {
    message.warning('若填写限定手机号，请输入正确的 11 位手机号')
    return
  }
  inviteCreating.value = true
  try {
    const created = await createCompanyInvitation(companyId.value, {
      role: inviteForm.value.role,
      inviteePhone: phone || undefined,
      note: inviteForm.value.note.trim() || undefined,
      expiresInDays: 7,
    })
    generatedInviteUrl.value = `${window.location.origin}${created.invitePath}`
    message.success('邀请链接已生成，可复制发送给协作成员')
    await loadData()
  } catch (err) {
    message.error(apiErrorMessage(err, '生成邀请失败'))
  } finally {
    inviteCreating.value = false
  }
}

async function copyInviteUrl() {
  if (!generatedInviteUrl.value) return
  try {
    await navigator.clipboard.writeText(generatedInviteUrl.value)
    message.success('邀请链接已复制到剪贴板')
  } catch {
    message.info('请手动复制上方邀请链接')
  }
}

async function handleRevokeInvite(inv: CompanyInvitationItem) {
  if (!companyId.value || busyInviteId.value) return
  busyInviteId.value = inv.id
  try {
    await revokeCompanyInvitation(companyId.value, inv.id)
    message.success('已撤销该邀请')
    await loadData()
  } catch (err) {
    message.error(apiErrorMessage(err, '撤销失败'))
  } finally {
    busyInviteId.value = null
  }
}

// ── 成员角色与状态管理 ──
async function handleChangeRole(member: CompanyMemberItem, role: Exclude<CompanyRole, 'owner'>) {
  if (!companyId.value || member.role === role || busyUserId.value) return
  busyUserId.value = member.userId
  try {
    await updateCompanyMember(companyId.value, member.userId, { role })
    message.success(`已调整为「${ROLE_LABELS[role]}」`)
    await loadData()
  } catch (err) {
    message.error(apiErrorMessage(err, '调整角色失败'))
  } finally {
    busyUserId.value = null
  }
}

async function handleToggleStatus(member: CompanyMemberItem) {
  if (!companyId.value || busyUserId.value) return
  const nextStatus = member.status === 'active' ? 'disabled' : 'active'
  busyUserId.value = member.userId
  try {
    await updateCompanyMember(companyId.value, member.userId, { status: nextStatus })
    message.success(nextStatus === 'disabled' ? '已停用该成员访问权限' : '已恢复该成员访问权限')
    await loadData()
  } catch (err) {
    message.error(apiErrorMessage(err, '更新成员状态失败'))
  } finally {
    busyUserId.value = null
  }
}

async function handleRemoveMember(member: CompanyMemberItem) {
  if (!companyId.value || busyUserId.value) return
  busyUserId.value = member.userId
  try {
    await removeCompanyMember(companyId.value, member.userId)
    message.success('已取消该成员授权')
    await loadData()
  } catch (err) {
    message.error(apiErrorMessage(err, '取消授权失败'))
  } finally {
    busyUserId.value = null
  }
}

async function handleLeaveCompany() {
  if (!companyId.value || isOwner.value || leaving.value) return
  leaving.value = true
  try {
    await leaveCompany(companyId.value)
    await authStore.fetchProfile()
    message.success('已退出该企业')
    await router.push('/mine/companies')
  } catch (err) {
    message.error(apiErrorMessage(err, '退出企业失败'))
  } finally {
    leaving.value = false
  }
}
</script>

<template>
  <div class="members-page">
    <div class="page-header">
      <div>
        <h2>成员与权限</h2>
        <p class="subtitle">
          {{ companyName }} · 邀请兼职会计、出纳或合伙人协同查账与做账，各自账号独立登录、全程审计留痕
        </p>
      </div>
      <NSpace>
        <NButton v-if="isOwner" type="primary" @click="openInviteModal">
          <template #icon><i class="ri-user-add-line" /></template>
          邀请成员
        </NButton>
        <NPopconfirm
          v-else-if="companyId"
          positive-text="确认退出"
          negative-text="取消"
          @positive-click="handleLeaveCompany"
        >
          <template #trigger>
            <NButton secondary type="error" :loading="leaving">退出该企业</NButton>
          </template>
          确定退出当前企业协作吗？退出后将立即失去该企业账套访问权，如需再次加入需由企业所有者重新邀请。
        </NPopconfirm>
      </NSpace>
    </div>

    <NSpin :show="loading">
      <!-- 双人复核策略 -->
      <NCard :bordered="false" class="section-card mb-4">
        <div class="policy-row">
          <div class="policy-copy">
            <div class="policy-title">
              <span>凭证双人复核（制单与审核分离）</span>
              <NTag size="tiny" :type="postingPolicy === 'maker_checker' ? 'success' : 'default'" :bordered="false">
                {{ postingPolicy === 'maker_checker' ? '已开启' : '未开启' }}
              </NTag>
            </div>
            <p class="policy-desc">
              开启后，任何成员制单生成的凭证必须由<strong>另一位有审核权的人</strong>（如老板或另一名会计）复核后才能过账，适合「兼职会计做账 + 老板把关」。
            </p>
          </div>
          <NSwitch
            v-if="isOwner"
            :value="postingPolicy === 'maker_checker'"
            :loading="policySaving"
            @update:value="handleToggleMakerChecker"
          />
        </div>
      </NCard>

      <!-- 成员列表 -->
      <NCard :bordered="false" class="section-card mb-4">
        <div class="card-section-title">企业成员（{{ members.length }}）</div>
        <div class="member-list">
          <div v-for="m in members" :key="m.userId" class="member-row">
            <div class="member-avatar">{{ m.nickname?.[0] || '成' }}</div>
            <div class="member-info">
              <div class="member-name-line">
                <span class="member-name">{{ m.nickname || m.phoneMasked || m.userId }}</span>
                <NTag size="small" :type="ROLE_TAG_TYPES[m.role]" :bordered="false">
                  {{ ROLE_LABELS[m.role] }}
                </NTag>
                <NTag v-if="m.status === 'disabled'" size="small" type="error" :bordered="false">
                  已停用
                </NTag>
              </div>
              <div class="member-meta">
                <span v-if="m.phoneMasked">手机号：{{ m.phoneMasked }}</span>
                <span>{{ ROLE_DESCRIPTIONS[m.role] }}</span>
              </div>
            </div>
            <div v-if="isOwner && !m.isOwner" class="member-actions">
              <NSelect
                size="small"
                style="width: 112px"
                :value="m.role === 'owner' ? 'accountant' : m.role"
                :options="inviteRoleShortOptions"
                :disabled="busyUserId === m.userId"
                @update:value="(val) => handleChangeRole(m, val)"
              />
              <NButton
                size="small"
                secondary
                :disabled="busyUserId === m.userId"
                :loading="busyUserId === m.userId"
                @click="handleToggleStatus(m)"
              >
                {{ m.status === 'active' ? '停用' : '启用' }}
              </NButton>
              <NPopconfirm
                positive-text="确认取消授权"
                negative-text="取消"
                @positive-click="handleRemoveMember(m)"
              >
                <template #trigger>
                  <NButton
                    size="small"
                    quaternary
                    type="error"
                    :disabled="busyUserId === m.userId"
                    :loading="busyUserId === m.userId"
                  >
                    取消授权
                  </NButton>
                </template>
                确定取消该成员的授权吗？取消后将立即失去本企业账套访问权并从成员列表移除，其在本企业下的 MCP 令牌也会同步失效；历史操作审计记录仍会保留，如需再次协作需重新邀请。
              </NPopconfirm>
            </div>
          </div>
        </div>
      </NCard>

      <!-- 待接受与历史邀请 -->
      <NCard v-if="isOwner" :bordered="false" class="section-card">
        <div class="card-section-title">邀请记录（{{ invitations.length }}）</div>
        <div v-if="!invitations.length" class="empty-tip">
          暂无邀请记录，点击右上角「邀请成员」生成一次性邀请链接发送给同事或外包会计。
        </div>
        <div v-else class="invite-list">
          <div v-for="inv in invitations" :key="inv.id" class="invite-row">
            <div class="invite-info">
              <div class="member-name-line">
                <NTag size="small" :type="ROLE_TAG_TYPES[inv.role]" :bordered="false">
                  {{ ROLE_LABELS[inv.role] }}
                </NTag>
                <NTag size="small" :type="INVITE_STATUS_TYPES[inv.status]" :bordered="false">
                  {{ INVITE_STATUS_LABELS[inv.status] }}
                </NTag>
                <span v-if="inv.note" class="invite-note">{{ inv.note }}</span>
              </div>
              <div class="member-meta">
                <span>
                  {{ inv.requiresPhoneMatch ? `限定手机号：${inv.inviteePhoneMasked}` : '不限手机号（一次性链接）' }}
                </span>
                <span v-if="inv.expiresAt">有效期至：{{ inv.expiresAt.slice(0, 10) }}</span>
              </div>
            </div>
            <NPopconfirm
              v-if="inv.status === 'pending'"
              positive-text="确认撤销"
              negative-text="取消"
              @positive-click="handleRevokeInvite(inv)"
            >
              <template #trigger>
                <NButton
                  size="small"
                  secondary
                  type="warning"
                  :disabled="busyInviteId === inv.id"
                  :loading="busyInviteId === inv.id"
                >
                  撤销邀请
                </NButton>
              </template>
              确定撤销该邀请链接吗？撤销后受邀人将无法再通过此链接加入。
            </NPopconfirm>
          </div>
        </div>
      </NCard>
    </NSpin>

    <!-- 邀请成员弹窗 -->
    <NModal v-model:show="inviteModalVisible" preset="card" title="邀请成员加入企业" style="max-width: 480px">
      <template v-if="!generatedInviteUrl">
        <NForm label-placement="top">
          <NFormItem label="分配角色">
            <NSelect v-model:value="inviteForm.role" :options="roleOptions" />
          </NFormItem>
          <NFormItem label="限定接收手机号（可选，留空则拿到链接即可加入一次）">
            <NInput v-model:value="inviteForm.inviteePhone" placeholder="如：13800138000" maxlength="11" />
          </NFormItem>
          <NFormItem label="备注（可选，仅内部可见）">
            <NInput v-model:value="inviteForm.note" placeholder="如：兼职张会计 / 合伙人李总" maxlength="60" />
          </NFormItem>
        </NForm>
        <div class="modal-footer">
          <NButton @click="inviteModalVisible = false">取消</NButton>
          <NButton type="primary" :loading="inviteCreating" @click="handleCreateInvite">
            生成邀请链接（7 天有效）
          </NButton>
        </div>
      </template>

      <template v-else>
        <NAlert type="success" :bordered="false" style="margin-bottom: 14px">
          邀请链接已生成（一次性有效，7 天内可使用）。请发送给受邀人，对方登录后即可直接加入。
        </NAlert>
        <NInput :value="generatedInviteUrl" readonly type="textarea" :autosize="{ minRows: 2, maxRows: 3 }" />
        <div class="modal-footer" style="margin-top: 14px">
          <NButton @click="inviteModalVisible = false">关闭</NButton>
          <NButton type="primary" @click="copyInviteUrl">
            <template #icon><i class="ri-file-copy-line" /></template>
            复制邀请链接
          </NButton>
        </div>
      </template>
    </NModal>
  </div>
</template>

<style scoped>
.members-page {
  max-width: var(--page-width);
  margin: 0 auto;
  padding: 20px 24px 40px;
}

.page-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 20px;
}

.page-header h2 {
  margin: 0;
  font-size: 20px;
  font-weight: 700;
  color: var(--solo-text-primary);
}

.subtitle {
  margin: 4px 0 0;
  color: var(--solo-text-muted);
  font-size: 13px;
}

.section-card {
  border-radius: var(--solo-radius);
  background: var(--solo-bg-card);
  border: 1px solid var(--solo-border);
}

.mb-4 {
  margin-bottom: 16px;
}

.card-section-title {
  font-size: 14px;
  font-weight: 600;
  color: var(--solo-text-primary);
  margin-bottom: 14px;
}

.policy-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 20px;
}

.policy-title {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 14px;
  font-weight: 600;
  color: var(--solo-text-primary);
}

.policy-desc {
  margin: 6px 0 0;
  font-size: 12.5px;
  color: var(--solo-text-secondary);
  line-height: 1.6;
}

.member-list,
.invite-list {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.member-row,
.invite-row {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 12px 14px;
  border-radius: var(--solo-radius-sm);
  border: 1px solid var(--solo-border);
  background: var(--solo-bg-soft);
}

.member-avatar {
  width: 36px;
  height: 36px;
  border-radius: 50%;
  background: var(--solo-primary);
  color: var(--solo-bg-card);
  display: flex;
  align-items: center;
  justify-content: center;
  font-weight: 600;
  flex-shrink: 0;
}

.member-info,
.invite-info {
  flex: 1;
  min-width: 0;
}

.member-name-line {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.member-name {
  font-weight: 600;
  color: var(--solo-text-primary);
}

.invite-note {
  font-size: 12.5px;
  color: var(--solo-text-primary);
  font-weight: 500;
}

.member-meta {
  margin-top: 4px;
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  font-size: 12px;
  color: var(--solo-text-muted);
}

.member-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}

.empty-tip {
  color: var(--solo-text-muted);
  font-size: 13px;
  padding: 12px 0;
}

.modal-footer {
  display: flex;
  justify-content: flex-end;
  gap: 10px;
}

@media (max-width: 720px) {
  .member-row,
  .invite-row,
  .policy-row {
    flex-direction: column;
    align-items: flex-start;
  }
}
</style>
