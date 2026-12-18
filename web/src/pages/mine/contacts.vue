<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import {
  NAlert, NButton, NCard, NCheckbox, NDatePicker, NForm, NFormItem, NInput, NModal, NSelect, NSpin, NSwitch, NTabPane, NTabs, NTag, useMessage,
} from 'naive-ui'
import {
  createAuxiliary, deactivateAuxiliary, deleteAuxiliary, listAuxiliary, mergePartner, previewPartnerMerge, updateAuxiliary,
} from '@/api/auxiliary'
import type { AuxiliaryItem, AuxiliaryKind, PartnerMergePreview } from '@/api/auxiliary'
import { SoloEmpty } from '@/components/ui'

const router = useRouter()
const message = useMessage()

const kind = ref<AuxiliaryKind>('partner')
const keyword = ref('')
const includeInactive = ref(false)
const loading = ref(false)
const items = ref<AuxiliaryItem[]>([])
const total = ref(0)

const showModal = ref(false)
const saving = ref(false)
const editing = ref<AuxiliaryItem | null>(null)
const form = ref({
  name: '',
  code: '',
  type: 'both' as 'customer' | 'supplier' | 'both' | 'person',
  taxId: '',
  contact: '',
  phone: '',
  address: '',
  mnemonic: '',
  department: '',
})

const typeOptions = [
  { label: '客户', value: 'customer' },
  { label: '供应商', value: 'supplier' },
  { label: '客户 + 供应商', value: 'both' },
  { label: '个人（股东/员工）', value: 'person' },
]

const kindLabel = computed(
  () => ({ partner: '往来单位', department: '部门', project: '项目', employee: '职员' })[kind.value],
)

async function load() {
  loading.value = true
  try {
    const data = await listAuxiliary(kind.value, {
      keyword: keyword.value.trim() || undefined,
      includeInactive: includeInactive.value,
      pageSize: 200,
    })
    items.value = data.items
    total.value = data.total
  } catch {
    message.error('加载档案失败')
  } finally {
    loading.value = false
  }
}

watch([kind, includeInactive], load)

function openCreate() {
  editing.value = null
  form.value = { name: '', code: '', type: 'both', taxId: '', contact: '', phone: '', address: '', mnemonic: '', department: '' }
  showModal.value = true
}

function openEdit(item: AuxiliaryItem) {
  editing.value = item
  form.value = {
    name: item.name,
    code: item.code,
    type: (item.type as 'customer' | 'supplier' | 'both' | 'person') || 'both',
    taxId: item.taxId || '',
    contact: item.contact || '',
    phone: item.phone || '',
    address: item.address || '',
    mnemonic: item.mnemonic || '',
    department: item.department || '',
  }
  showModal.value = true
}

async function save() {
  if (!form.value.name.trim()) {
    message.warning('名称不能为空')
    return
  }
  saving.value = true
  try {
    const payload: Record<string, unknown> = {
      name: form.value.name.trim(),
      code: form.value.code.trim() || undefined,
    }
    if (kind.value === 'partner') {
      Object.assign(payload, {
        type: form.value.type,
        taxId: form.value.taxId.trim(),
        contact: form.value.contact.trim(),
        phone: form.value.phone.trim(),
        address: form.value.address.trim(),
        mnemonic: form.value.mnemonic.trim(),
      })
    } else if (kind.value === 'employee') {
      payload.department = form.value.department.trim()
    }
    if (editing.value) {
      await updateAuxiliary(kind.value, editing.value.id, payload)
      message.success('已保存')
    } else {
      await createAuxiliary(kind.value, payload)
      message.success('已新增')
    }
    showModal.value = false
    await load()
  } catch (error: unknown) {
    const detail = (error as { response?: { data?: { detail?: { message?: string } | string } } })?.response?.data?.detail
    message.error(typeof detail === 'string' ? detail : detail?.message || '保存失败')
  } finally {
    saving.value = false
  }
}

async function toggleActive(item: AuxiliaryItem) {
  try {
    if (item.isActive) {
      await deactivateAuxiliary(kind.value, item.id)
      message.success('已停用，历史凭证仍显示原名称')
    } else {
      await updateAuxiliary(kind.value, item.id, { isActive: true })
      message.success('已启用')
    }
    await load()
  } catch {
    message.error('操作失败')
  }
}

async function remove(item: AuxiliaryItem) {
  try {
    await deleteAuxiliary(kind.value, item.id)
    message.success('已删除')
    await load()
  } catch (error: unknown) {
    const detail = (error as { response?: { data?: { detail?: { message?: string } | string } } })?.response?.data?.detail
    message.error(typeof detail === 'string' ? detail : detail?.message || '该档案已被凭证引用，只能停用')
  }
}

function viewSubLedger(item: AuxiliaryItem) {
  router.push({
    path: '/ledger/books',
    query: { book: 'auxiliary-sub-ledger', kind: kind.value, itemId: item.id },
  })
}

const showMergeModal = ref(false)
const mergeLoading = ref(false)
const mergeSubmitting = ref(false)
const mergePreview = ref<PartnerMergePreview | null>(null)
const mergeSource = ref<AuxiliaryItem | null>(null)
const mergeTargetOptions = ref<{ label: string; value: string }[]>([])
const mergeForm = ref({
  targetPartnerId: '' as string,
  occurDate: '' as string,
  reason: '',
  rebindDrafts: true,
  deactivateSource: true,
})
const mergeIdempotencyKey = ref('')

function makeMergeIdempotencyKey(sourceId: string): string {
  const rand = typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
    ? crypto.randomUUID()
    : `${Date.now()}-${Math.random().toString(36).slice(2, 10)}`
  return `partner-merge-${sourceId}-${rand}`
}

watch(
  mergeForm,
  () => {
    if (mergeSource.value) {
      mergeIdempotencyKey.value = makeMergeIdempotencyKey(mergeSource.value.id)
    }
  },
  { deep: true },
)

const canSubmitMerge = computed(() => {
  if (!mergePreview.value || !mergeSource.value) return false
  if (mergePreview.value.boundShareholderName) return false
  if (!mergeForm.value.targetPartnerId) return false
  if (mergePreview.value.balances.length > 0 && !mergeForm.value.occurDate) return false
  return true
})

async function openMerge(item: AuxiliaryItem) {
  mergeSource.value = item
  mergePreview.value = null
  mergeForm.value = {
    targetPartnerId: '',
    occurDate: '',
    reason: '',
    rebindDrafts: true,
    deactivateSource: true,
  }
  mergeIdempotencyKey.value = makeMergeIdempotencyKey(item.id)
  showMergeModal.value = true
  mergeLoading.value = true
  try {
    const [preview, partnersRes] = await Promise.all([
      previewPartnerMerge(item.id),
      listAuxiliary('partner', { includeInactive: false, pageSize: 500 }),
    ])
    mergePreview.value = preview
    mergeForm.value.occurDate = preview.defaultOccurDate || ''
    mergeTargetOptions.value = partnersRes.items
      .filter((partner) => partner.id !== item.id)
      .map((partner) => ({
        label: partner.code ? `${partner.name}（${partner.code}）` : partner.name,
        value: partner.id,
      }))
    // 默认预选同字根/最短去重候选，减少人工查找（不自动提交）
    const simplified = item.name.replace(/股份/g, '')
    const suggested = partnersRes.items.find(
      (partner) => partner.id !== item.id && (partner.name === simplified || partner.name.includes(simplified) || simplified.includes(partner.name)),
    )
    if (suggested) {
      mergeForm.value.targetPartnerId = suggested.id
    }
  } catch (error: unknown) {
    const detail = (error as { response?: { data?: { detail?: { message?: string } | string } } })?.response?.data?.detail
    message.error(typeof detail === 'string' ? detail : detail?.message || '加载客商合并预检信息失败')
    showMergeModal.value = false
  } finally {
    mergeLoading.value = false
  }
}

async function submitMerge() {
  if (!mergeSource.value || !canSubmitMerge.value || mergeSubmitting.value) return
  mergeSubmitting.value = true
  try {
    const result = await mergePartner(
      mergeSource.value.id,
      {
        targetPartnerId: mergeForm.value.targetPartnerId,
        occurDate: mergePreview.value && mergePreview.value.balances.length > 0 ? mergeForm.value.occurDate : undefined,
        reason: mergeForm.value.reason.trim(),
        rebindDrafts: mergeForm.value.rebindDrafts,
        deactivateSource: mergeForm.value.deactivateSource,
      },
      mergeIdempotencyKey.value,
    )
    const voucherNo = result.entry?.voucherNo || result.entry?.voucher_no || ''
    const parts: string[] = []
    if (result.transferredBalances.length > 0) {
      parts.push(voucherNo ? `已生成结转凭证 ${voucherNo}` : '已生成往来结转凭证')
    }
    if (result.reboundDraftCount > 0) {
      parts.push(`改绑 ${result.reboundDraftCount} 笔草稿`)
    }
    if (result.deactivated) {
      parts.push('已停用旧客商')
    }
    message.success(parts.length ? `合并完成：${parts.join('，')}` : '客商合并完成')
    showMergeModal.value = false
    await load()
  } catch (error: unknown) {
    const detail = (error as { response?: { data?: { detail?: { message?: string } | string } } })?.response?.data?.detail
    message.error(typeof detail === 'string' ? detail : detail?.message || '合并客商失败')
  } finally {
    mergeSubmitting.value = false
  }
}

onMounted(load)
</script>

<template>
  <div class="report-container">
    <div class="report-header">
      <div class="report-header-left">
        <NButton text class="report-back-btn" @click="router.push({ path: '/ledger/books', query: { book: 'partner-balances' } })">
          <template #icon><i class="ri-arrow-left-line" /></template>
          前往会计账簿
        </NButton>
        <div class="report-title-section">
          <h2>辅助核算档案</h2>
          <p class="report-subtitle">往来单位 / 部门 / 项目 / 职员：凭证关联档案后，核算项目余额表、明细账与组合表才能按维度出表</p>
        </div>
      </div>
      <div class="report-header-right">
        <NButton type="primary" @click="openCreate">
          <template #icon><i class="ri-add-line" /></template>
          新增{{ kindLabel }}
        </NButton>
      </div>
    </div>

    <div class="filter-bar mb-4">
      <NInput v-model:value="keyword" placeholder="名称 / 编码 / 助记码" style="width: 260px;" clearable @keyup.enter="load" />
      <NButton @click="load">查询</NButton>
      <span class="switch-label">显示已停用</span>
      <NSwitch v-model:value="includeInactive" size="small" />
      <span class="total-hint">共 {{ total }} 个档案</span>
    </div>

    <NTabs v-model:value="kind" type="line" animated>
      <NTabPane name="partner" tab="往来单位" />
      <NTabPane name="department" tab="部门" />
      <NTabPane name="project" tab="项目" />
      <NTabPane name="employee" tab="职员" />
    </NTabs>

    <p v-if="kind === 'employee'" class="sync-hint">
      <i class="ri-information-line" />
      「职员」与薪酬管理员工名册同源同步：在此新增或停用将同步到工资表名册。
    </p>

    <NCard :bordered="false" class="report-card">
      <div class="report-table-wrapper">
        <table class="report-table">
          <thead>
            <tr>
              <th style="width: 110px;">编码</th>
              <!-- 名称列吃剩余空间：其余列固定宽后容器一窄就被挤成竖排，min-width 防挤压 -->
              <th style="min-width: 200px;">名称</th>
              <th v-if="kind === 'partner'" style="width: 130px;">类型</th>
              <th v-if="kind === 'partner'" style="width: 200px;">税号</th>
              <th v-if="kind === 'partner'" style="width: 130px;">联系人</th>
              <th v-if="kind === 'partner'" style="width: 140px;">电话</th>
              <th v-if="kind === 'employee'" style="width: 180px;">所属部门</th>
              <th v-if="kind === 'employee'" style="width: 110px;">身份</th>
              <th style="width: 90px;">状态</th>
              <th style="width: 260px; text-align: right;">操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="item in items" :key="item.id" :class="{ inactive: !item.isActive }">
              <td class="mono">{{ item.code || '—' }}</td>
              <td>{{ item.name }}</td>
              <td v-if="kind === 'partner'">
                <NTag size="small" :bordered="false">
                  {{ item.type === 'customer' ? '客户' : item.type === 'supplier' ? '供应商' : item.type === 'person' ? '个人' : '客户+供应商' }}
                </NTag>
              </td>
              <td v-if="kind === 'partner'" class="mono">{{ item.taxId || '—' }}</td>
              <td v-if="kind === 'partner'">{{ item.contact || '—' }}</td>
              <td v-if="kind === 'partner'">{{ item.phone || '—' }}</td>
              <td v-if="kind === 'employee'">{{ item.department || '—' }}</td>
              <td v-if="kind === 'employee'">
                <NTag v-if="item.isOwner" size="small" type="info" :bordered="false">股东/负责人</NTag>
                <span v-else>员工</span>
              </td>
              <td>
                <NTag size="small" :type="item.isActive ? 'success' : 'default'" :bordered="false">
                  {{ item.isActive ? '启用' : '停用' }}
                </NTag>
              </td>
              <td class="actions">
                <NButton size="tiny" text type="primary" @click="viewSubLedger(item)">查明细账</NButton>
                <NButton size="tiny" text type="primary" @click="openEdit(item)">编辑</NButton>
                <NButton v-if="kind === 'partner'" size="tiny" text type="primary" @click="openMerge(item)">合并</NButton>
                <NButton size="tiny" text @click="toggleActive(item)">{{ item.isActive ? '停用' : '启用' }}</NButton>
                <NButton size="tiny" text type="error" @click="remove(item)">删除</NButton>
              </td>
            </tr>
            <tr v-if="items.length === 0">
              <td :colspan="kind === 'partner' ? 8 : kind === 'employee' ? 6 : 4" class="report-empty-cell is-component">
                <SoloEmpty
                  variant="hint"
                  dense
                  :title="`还没有${kindLabel}档案`"
                  description="新增后即可在记账与凭证流程中挂接。"
                />
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </NCard>

    <NModal v-model:show="showModal" preset="card" :title="`${editing ? '编辑' : '新增'}${kindLabel}`" style="max-width: 520px;">
      <NForm label-placement="top">
        <NFormItem label="名称" required>
          <NInput v-model:value="form.name" placeholder="如：杭州甲科技有限公司 / 张三" maxlength="120" />
        </NFormItem>
        <NFormItem label="编码">
          <NInput v-model:value="form.code" placeholder="留空自动生成" maxlength="40" />
        </NFormItem>
        <template v-if="kind === 'partner'">
          <NFormItem label="类型">
            <NSelect v-model:value="form.type" :options="typeOptions" />
          </NFormItem>
          <NFormItem label="纳税人识别号">
            <NInput v-model:value="form.taxId" maxlength="32" />
          </NFormItem>
          <div class="form-grid">
            <NFormItem label="联系人"><NInput v-model:value="form.contact" maxlength="32" /></NFormItem>
            <NFormItem label="电话"><NInput v-model:value="form.phone" maxlength="32" /></NFormItem>
          </div>
          <NFormItem label="地址"><NInput v-model:value="form.address" maxlength="120" /></NFormItem>
          <NFormItem label="助记码">
            <NInput v-model:value="form.mnemonic" placeholder="留空按名称自动生成" maxlength="32" />
          </NFormItem>
        </template>
        <template v-else-if="kind === 'employee'">
          <NFormItem label="所属部门">
            <NInput v-model:value="form.department" placeholder="如：研发部 / 市场部（可选）" maxlength="64" />
          </NFormItem>
        </template>
      </NForm>
      <template #footer>
        <div class="modal-footer">
          <NButton @click="showModal = false">取消</NButton>
          <NButton type="primary" :loading="saving" @click="save">保存</NButton>
        </div>
      </template>
    </NModal>

    <NModal v-model:show="showMergeModal" preset="card" title="合并往来单位" style="max-width: 600px;">
      <NSpin :show="mergeLoading">
        <template v-if="mergeSource">
          <div class="merge-source-box">
            <div class="merge-source-label">待合并（旧客商）</div>
            <div class="merge-source-name">
              <span>{{ mergeSource.name }}</span>
              <span v-if="mergeSource.code" class="merge-code mono">{{ mergeSource.code }}</span>
              <NTag v-if="!mergeSource.isActive" size="small" :bordered="false">已停用</NTag>
            </div>
          </div>

          <NAlert v-if="mergePreview?.boundShareholderName" type="error" class="mb-3" :show-icon="true">
            该往来单位已绑定在册股东「{{ mergePreview.boundShareholderName }}」，请在薪酬/股东名册中调整后再合并。
          </NAlert>

          <NForm label-placement="top">
            <NFormItem label="合并到（目标启用客商）" required>
              <NSelect
                v-model:value="mergeForm.targetPartnerId"
                filterable
                clearable
                placeholder="搜索并选择要并入的目标往来单位"
                :options="mergeTargetOptions"
              />
            </NFormItem>

            <div class="merge-section">
              <div class="merge-section-title">待结转已过账往来余额</div>
              <table v-if="mergePreview && mergePreview.balances.length > 0" class="merge-balance-table">
                <thead>
                  <tr>
                    <th>科目</th>
                    <th style="width: 72px;">方向</th>
                    <th style="width: 120px; text-align: right;">余额</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="row in mergePreview.balances" :key="row.accountCode">
                    <td>{{ row.accountCode }} {{ row.accountName }}</td>
                    <td>{{ row.direction === 'debit' ? '借方' : '贷方' }}</td>
                    <td class="mono" style="text-align: right;">¥{{ row.amount }}</td>
                  </tr>
                </tbody>
              </table>
              <p v-else class="merge-empty-hint">
                当前无已过账往来余额，合并后不会生成结转凭证，仅处理草稿并停用旧客商。
              </p>
            </div>

            <NAlert v-if="mergePreview?.agingResetWarning" type="warning" class="mb-3" :show-icon="true">
              该客商存在应收欠款或应付欠款余额，生成结转凭证后，新客商账上该笔欠款的账龄将按结转日期重新起算。
            </NAlert>

            <template v-if="mergePreview && mergePreview.balances.length > 0">
              <NFormItem label="结转凭证日期（须落在未关账期间）" required>
                <NDatePicker
                  v-model:formatted-value="mergeForm.occurDate"
                  value-format="yyyy-MM-dd"
                  type="date"
                  fast-month-select
                  :clearable="false"
                  style="width: 100%;"
                />
                <template #feedback>
                  <span v-if="mergePreview.latestPostedDate">
                    不得早于该客商最晚已过账凭证日期（{{ mergePreview.latestPostedDate }}）
                  </span>
                </template>
              </NFormItem>
            </template>

            <div v-if="mergePreview && mergePreview.draftCount > 0" class="merge-checkbox-row">
              <NCheckbox v-model:checked="mergeForm.rebindDrafts">
                同步将 {{ mergePreview.draftCount }} 笔未过账草稿凭证（及对应未入账发票）改绑到目标客商
              </NCheckbox>
            </div>

            <div class="merge-checkbox-row">
              <NCheckbox v-model:checked="mergeForm.deactivateSource">
                合并完成后停用旧客商（保留历史凭证可查，防止后续误选）
              </NCheckbox>
            </div>

            <NFormItem label="合并备注（选填）" class="mt-2">
              <NInput v-model:value="mergeForm.reason" placeholder="如：纠正客商名称多字，合并期初余额" maxlength="100" />
            </NFormItem>
          </NForm>
        </template>
      </NSpin>
      <template #footer>
        <div class="modal-footer">
          <NButton @click="showMergeModal = false">取消</NButton>
          <NButton type="primary" :loading="mergeSubmitting" :disabled="!canSubmitMerge" @click="submitMerge">
            确认合并并结转
          </NButton>
        </div>
      </template>
    </NModal>
  </div>
</template>

<style scoped>
.mb-4 { margin-bottom: 16px; }
.report-header { align-items: flex-start; }
.report-header-right { display: flex; gap: 8px; }
.filter-bar {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 10px 16px;
  background: var(--solo-bg-card);
  border: 1px solid var(--solo-border);
  border-radius: 8px;
}
.sync-hint {
  display: flex;
  align-items: center;
  gap: 6px;
  margin: 0 0 12px;
  font-size: 12px;
  color: var(--solo-text-muted);
}
.switch-label { font-size: 12px; color: var(--solo-text-muted); }
.total-hint { margin-left: auto; font-size: 12px; color: var(--solo-text-muted); }
.report-table-wrapper { overflow-x: auto; }
.mono { font-variant-numeric: tabular-nums; }
.actions { text-align: right; white-space: nowrap; }
.actions :deep(.n-button) { margin-left: 10px; }
.inactive td { color: var(--solo-text-muted); }
.form-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
.modal-footer { display: flex; justify-content: flex-end; gap: 8px; }
.mb-3 { margin-bottom: 12px; }
.mt-2 { margin-top: 8px; }
.merge-source-box {
  padding: 10px 12px;
  border-radius: 8px;
  border: 1px solid var(--solo-border);
  background: var(--solo-bg-subtle);
  margin-bottom: 14px;
}
.merge-source-label { font-size: 12px; color: var(--solo-text-muted); margin-bottom: 4px; }
.merge-source-name { display: flex; align-items: center; gap: 8px; font-weight: 600; color: var(--solo-text); }
.merge-code { font-size: 12px; color: var(--solo-text-muted); font-weight: 400; }
.merge-section {
  padding: 10px 12px;
  border-radius: 8px;
  border: 1px solid var(--solo-border);
  background: var(--solo-bg-card);
  margin-bottom: 12px;
}
.merge-section-title { font-size: 13px; font-weight: 600; margin-bottom: 8px; color: var(--solo-text); }
.merge-balance-table { width: 100%; border-collapse: collapse; font-size: 13px; }
.merge-balance-table th {
  text-align: left;
  font-weight: 500;
  color: var(--solo-text-muted);
  padding: 4px 0 6px;
  border-bottom: 1px solid var(--solo-border);
}
.merge-balance-table td { padding: 6px 0; border-bottom: 1px solid var(--solo-border); }
.merge-balance-table tr:last-child td { border-bottom: none; }
.merge-empty-hint { margin: 0; font-size: 12px; color: var(--solo-text-muted); }
.merge-checkbox-row { margin-bottom: 8px; }
</style>
