<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import {
  NAlert, NButton, NCheckbox, NDatePicker, NForm, NFormItem, NInput,
  NModal, NRadioButton, NRadioGroup, NSelect, NSpace, NTabPane, NTabs, useMessage,
} from 'naive-ui'
import dayjs from 'dayjs'
import {
  linkExpenseToEntry,
  settleExpense,
  transferExpenseToLedger,
} from '@/api/private-expense'
import type { PrivateExpense } from '@/api/private-expense'
import { formatMoney } from '@/utils/format'

const props = defineProps<{
  show: boolean
  expense: PrivateExpense | null
  initialTab?: 'transfer' | 'link' | 'settle'
  officialEntries: any[]
}>()

const emit = defineEmits<{
  'update:show': [value: boolean]
  success: []
}>()

const message = useMessage()
const activeTab = ref<'transfer' | 'link' | 'settle'>('transfer')
const submitting = ref(false)

const EXPENSE_LEDGER_CATEGORIES = [
  '信息技术服务费', '办公费', '差旅费', '交通费', '业务招待费',
  '快递物流费', '通讯费', '培训费', '手续费', '押金保证金', '其他支出',
].map(c => ({ label: c, value: c }))

const INCOME_LEDGER_CATEGORIES = [
  '主营业务收入', '其他业务收入', '营业外收入',
].map(c => ({ label: c, value: c }))

const CATEGORY_MAP: Record<string, string> = {
  'AI/软件订阅': '信息技术服务费',
  '云主机/算力': '信息技术服务费',
  '打印复印': '办公费',
  '办公用品': '办公费',
  '快递物流': '快递物流费',
  '交通差旅': '差旅费',
  '业务招待': '业务招待费',
  '通讯网络': '通讯费',
  '资料/培训': '培训费',
  '设计/技术服务': '信息技术服务费',
  '小额采购': '办公费',
  '平台服务费': '手续费',
  '押金保证金': '押金保证金',
}

const transferForm = ref({
  title: '',
  category: '信息技术服务费',
  occur_date: '',
  billing_status: 'has_invoice' as 'has_invoice' | 'no_invoice',
  invoice_number: '',
  fund_destination: 'private_account' as 'private_account' | 'company_account',
  mark_tax_adjustment: false,
  note: '',
})

const linkForm = ref({
  entry_id: '',
  note: '',
})

const settleForm = ref({
  status: 'returned' as 'returned' | 'archived_offbook' | 'open',
  settled_at: dayjs().format('YYYY-MM-DD'),
  note: '',
})

const isIncome = computed(() => {
  const row = props.expense
  if (!row) return false
  return row.record_type ? row.record_type === 'income' : row.direction === 'income'
})

const isDeposit = computed(() => {
  const row = props.expense
  if (!row) return false
  return row.record_type === 'deposit' || row.category === '押金保证金'
})

const ledgerCategoryOptions = computed(() => (
  isIncome.value ? INCOME_LEDGER_CATEGORIES : EXPENSE_LEDGER_CATEGORIES
))

const candidateEntries = computed(() => {
  const targetDir = isIncome.value ? 'income' : 'expense'
  return (props.officialEntries || [])
    .filter((e: any) => e.voucherStatus !== 'reversed' && e.direction === targetDir)
    .map((e: any) => ({
      value: e.id,
      label: `[${String(e.occurDate || '').slice(0, 10)}] ${e.title} · ¥${Number(e.amount || 0).toFixed(2)}${e.voucherRef ? ` (${e.voucherRef})` : ''}`,
    }))
})

watch(
  () => [props.show, props.expense, props.initialTab] as const,
  ([visible, row, tab]) => {
    if (!visible || !row) return
    activeTab.value = tab || (isDeposit.value ? 'settle' : 'transfer')

    const income = row.record_type ? row.record_type === 'income' : row.direction === 'income'
    const isPermNoInv = row.tax_deduct_expectation === 'permanent_no_invoice'

    transferForm.value = {
      title: row.title || '',
      category: income
        ? '主营业务收入'
        : (CATEGORY_MAP[row.category] || (row.record_type === 'deposit' ? '押金保证金' : '其他支出')),
      occur_date: row.occur_date || dayjs().format('YYYY-MM-DD'),
      billing_status: isPermNoInv ? 'no_invoice' : (row.invoice_status === 'has_invoice' ? 'has_invoice' : (income ? 'has_invoice' : 'has_invoice')),
      invoice_number: '',
      fund_destination: 'private_account',
      mark_tax_adjustment: !income && isPermNoInv,
      note: '',
    }

    linkForm.value = {
      entry_id: row.linked_entry_id || '',
      note: '',
    }

    settleForm.value = {
      status: isDeposit.value ? 'returned' : 'archived_offbook',
      settled_at: dayjs().format('YYYY-MM-DD'),
      note: '',
    }
  },
  { immediate: true },
)

async function handleTransfer() {
  if (!props.expense) return
  submitting.value = true
  try {
    const res = await transferExpenseToLedger(props.expense.id, {
      title: transferForm.value.title.trim() || props.expense.title,
      category: transferForm.value.category,
      occur_date: transferForm.value.occur_date,
      billing_status: transferForm.value.billing_status,
      invoice_number: transferForm.value.invoice_number.trim(),
      fund_destination: isIncome.value ? transferForm.value.fund_destination : 'private_account',
      mark_tax_adjustment: !isIncome.value && transferForm.value.billing_status === 'no_invoice' && transferForm.value.mark_tax_adjustment,
      confirm: true,
      note: transferForm.value.note.trim(),
    })
    const refNo = res?.entry?.voucherRef ? `（凭证号 ${res.entry.voucherRef}）` : ''
    message.success(`已转入公司公账${refNo}`)
    emit('update:show', false)
    emit('success')
  } catch (e: any) {
    const detail = e?.response?.data?.detail || e?.response?.data?.message
    message.error(typeof detail === 'string' ? detail : '转入公账失败')
  } finally {
    submitting.value = false
  }
}

async function handleLink() {
  if (!props.expense) return
  if (!linkForm.value.entry_id) {
    message.warning('请选择要关联的正式公账凭证')
    return
  }
  submitting.value = true
  try {
    await linkExpenseToEntry(props.expense.id, linkForm.value.entry_id, linkForm.value.note.trim())
    message.success('已关联公账凭证')
    emit('update:show', false)
    emit('success')
  } catch (e: any) {
    const detail = e?.response?.data?.detail || e?.response?.data?.message
    message.error(typeof detail === 'string' ? detail : '关联失败')
  } finally {
    submitting.value = false
  }
}

async function handleSettle() {
  if (!props.expense) return
  submitting.value = true
  try {
    await settleExpense(
      props.expense.id,
      settleForm.value.status,
      settleForm.value.note.trim(),
      settleForm.value.settled_at,
    )
    const msgMap = {
      returned: '已标记为退回/结清',
      archived_offbook: '已确认仅留体外记录',
      open: '已恢复为待处理',
    }
    message.success(msgMap[settleForm.value.status])
    emit('update:show', false)
    emit('success')
  } catch (e: any) {
    const detail = e?.response?.data?.detail || e?.response?.data?.message
    message.error(typeof detail === 'string' ? detail : '操作失败')
  } finally {
    submitting.value = false
  }
}
</script>

<template>
  <NModal
    :show="show"
    preset="card"
    :title="expense ? `处理私账 · ${expense.title}` : '处理私账'"
    style="width: 560px; max-width: 94vw;"
    @update:show="emit('update:show', $event)"
  >
    <div v-if="expense" class="record-banner">
      <div class="banner-main">
        <strong>{{ expense.title }}</strong>
        <span class="banner-meta">
          {{ expense.occur_date }} · {{ expense.owner_name || '本人' }}
          <template v-if="expense.platform"> · {{ expense.platform }}</template>
        </span>
      </div>
      <div class="banner-amount" :class="isIncome ? 'income' : 'expense'">
        {{ isIncome ? '+' : '-' }}{{ formatMoney(expense.amount) }}
      </div>
    </div>

    <NTabs v-model:value="activeTab" type="segment" animated>
      <!-- Tab 1: 一键转入公账 -->
      <NTabPane name="transfer" tab="一键转入公账">
        <NForm label-placement="top" size="small" class="tab-form">
          <NAlert v-if="isIncome" type="info" :bordered="false" style="margin-bottom: 12px;">
            确认后将生成正式公账收入凭证（确认主营业务收入与增值税）；若钱暂在私户/平台，会挂在「122102 其他应收款-股东」，后续转入公户时可与银行流水直接核销。
          </NAlert>
          <NAlert v-else type="info" :bordered="false" style="margin-bottom: 12px;">
            确认后将生成正式公账「个人垫付」凭证并自动进入「垫付未报销汇总（2241）」，之后从公司公户打款归还即可正常核销。
          </NAlert>

          <NFormItem label="公账摘要">
            <NInput v-model:value="transferForm.title" maxlength="120" />
          </NFormItem>

          <div class="two-col">
            <NFormItem label="公账分类" class="col">
              <NSelect
                v-model:value="transferForm.category"
                :options="ledgerCategoryOptions"
                filterable
                tag
              />
            </NFormItem>
            <NFormItem label="入账日期" class="col">
              <NDatePicker
                v-model:formatted-value="transferForm.occur_date"
                value-format="yyyy-MM-dd"
                type="date"
                fast-month-select
                style="width: 100%;"
              />
            </NFormItem>
          </div>

          <NFormItem :label="isIncome ? '开票口径' : '发票情况'">
            <NRadioGroup v-model:value="transferForm.billing_status">
              <NRadioButton value="has_invoice">
                {{ isIncome ? '已补开发票' : '已取得合规发票' }}
              </NRadioButton>
              <NRadioButton value="no_invoice">
                {{ isIncome ? '无票收入申报' : '无票入公账' }}
              </NRadioButton>
            </NRadioGroup>
          </NFormItem>

          <NFormItem v-if="transferForm.billing_status === 'has_invoice'" label="发票号码（选填）">
            <NInput v-model:value="transferForm.invoice_number" placeholder="填入发票号便于后续核对" />
          </NFormItem>

          <div v-if="!isIncome && transferForm.billing_status === 'no_invoice'" class="tax-adj-box">
            <NCheckbox v-model:checked="transferForm.mark_tax_adjustment">
              标记为「无票支出，企业所得税汇算清缴时做纳税调增」
            </NCheckbox>
            <p class="tax-adj-hint">
              适用于海外 AI 订阅等真实经营但永久无国内发票的支出：账面正常计入费用并可由公户归还老板垫款，汇算清缴按税法要求做纳税调增。
            </p>
          </div>

          <NFormItem v-if="isIncome" label="资金落点">
            <NRadioGroup v-model:value="transferForm.fund_destination">
              <NRadioButton value="private_account">钱暂在私户/平台（挂 122102）</NRadioButton>
              <NRadioButton value="company_account">已转入公司公户（借 1002）</NRadioButton>
            </NRadioGroup>
          </NFormItem>

          <NFormItem label="处理说明（选填）">
            <NInput v-model:value="transferForm.note" placeholder="如：客户补开数电普票 / 已收到云服务发票" />
          </NFormItem>

          <NSpace justify="end">
            <NButton @click="emit('update:show', false)">取消</NButton>
            <NButton type="primary" :loading="submitting" @click="handleTransfer">
              确认生成公账凭证
            </NButton>
          </NSpace>
        </NForm>
      </NTabPane>

      <!-- Tab 2: 关联已有公账凭证 -->
      <NTabPane name="link" tab="关联已有凭证">
        <NForm label-placement="top" size="small" class="tab-form">
          <NAlert type="default" :bordered="false" style="margin-bottom: 12px;">
            如果这笔{{ isIncome ? '收入' : '支出' }}已经在发票导入、AI 记账或银行流水中入过公账，直接关联即可，不会重复生成凭证。
          </NAlert>
          <NFormItem label="选择已有正式公账凭证" required>
            <NSelect
              v-model:value="linkForm.entry_id"
              :options="candidateEntries"
              filterable
              clearable
              placeholder="搜索并选择对应的公账记录"
            />
          </NFormItem>
          <NFormItem label="关联备注（选填）">
            <NInput v-model:value="linkForm.note" placeholder="如：已于月底统一开票入账" />
          </NFormItem>
          <NSpace justify="end">
            <NButton @click="emit('update:show', false)">取消</NButton>
            <NButton type="primary" :loading="submitting" @click="handleLink">
              确认关联
            </NButton>
          </NSpace>
        </NForm>
      </NTabPane>

      <!-- Tab 3: 结清 / 押金退回 / 仅留体外 -->
      <NTabPane name="settle" tab="退回 / 留体外">
        <NForm label-placement="top" size="small" class="tab-form">
          <NFormItem label="处理方式">
            <NRadioGroup v-model:value="settleForm.status">
              <NRadioButton value="returned">
                {{ isDeposit ? '押金已退回' : '已体外结清' }}
              </NRadioButton>
              <NRadioButton value="archived_offbook">确认仅留体外（不入公账）</NRadioButton>
            </NRadioGroup>
          </NFormItem>
          <NFormItem label="处理日期">
            <NDatePicker
              v-model:formatted-value="settleForm.settled_at"
              value-format="yyyy-MM-dd"
              type="date"
              fast-month-select
              style="width: 100%;"
            />
          </NFormItem>
          <NFormItem label="说明（选填）">
            <NInput
              v-model:value="settleForm.note"
              placeholder="如：关店已退回个人支付宝 / 仅作老板真实成本参考"
            />
          </NFormItem>
          <NSpace justify="end">
            <NButton @click="emit('update:show', false)">取消</NButton>
            <NButton type="primary" :loading="submitting" @click="handleSettle">
              确认保存
            </NButton>
          </NSpace>
        </NForm>
      </NTabPane>
    </NTabs>
  </NModal>
</template>

<style scoped>
.record-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 14px;
  margin-bottom: 14px;
  border-radius: var(--solo-radius, 8px);
  background: var(--solo-bg-soft, #f1f4f8);
  border: 1px solid var(--solo-border-light, #e5e9f0);
}

.banner-main {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.banner-meta {
  font-size: 12px;
  color: var(--solo-text-muted);
}

.banner-amount {
  font-size: 18px;
  font-weight: 700;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.banner-amount.income {
  color: var(--solo-income, #0f7354);
}

.banner-amount.expense {
  color: var(--solo-expense, #bd3d3d);
}

.tab-form {
  margin-top: 12px;
}

.two-col {
  display: flex;
  gap: 12px;
}

.col {
  flex: 1;
  min-width: 0;
}

.tax-adj-box {
  padding: 10px 12px;
  margin-bottom: 12px;
  border-radius: 6px;
  background: rgba(245, 158, 11, 0.06);
  border: 1px dashed rgba(217, 119, 6, 0.35);
}

.tax-adj-hint {
  margin: 6px 0 0 22px;
  font-size: 11.5px;
  line-height: 1.5;
  color: var(--solo-text-muted);
}
</style>
