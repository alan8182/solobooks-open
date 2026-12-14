<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import dayjs from 'dayjs'
import {
  NButton,
  NDatePicker,
  NForm,
  NFormItem,
  NInput,
  NInputNumber,
  NModal,
  NRadioButton,
  NRadioGroup,
  NSelect,
  NSpace,
  NSwitch,
  useMessage,
} from 'naive-ui'
import type { Entry } from '@/api/types'
import { createReclassification } from '@/api/accounting'
import { listAuxiliary, type AuxiliaryItem } from '@/api/auxiliary'
import { getLedgerAccounts, type LedgerAccountOption } from '@/api/ledger'
import { reportErrorToast } from '@/utils/errorPresenter'
import { formatMoney, getCurrentMonth } from '@/utils/format'

const PARTNER_PREFIXES = ['1122', '1123', '2202', '2203', '1221', '2241', '3001']

const props = withDefaults(
  defineProps<{
    show: boolean
    accounts?: LedgerAccountOption[]
    initialMonth?: string
    initialFromAccountCode?: string
    initialFromPartnerId?: string
    initialFromPartnerName?: string
    initialFromDirection?: 'debit' | 'credit'
    initialAmount?: number
    initialToAccountCode?: string
    initialReason?: string
  }>(),
  {
    accounts: () => [],
    initialMonth: '',
    initialFromAccountCode: '',
    initialFromPartnerId: '',
    initialFromPartnerName: '',
    initialFromDirection: 'debit',
    initialAmount: 0,
    initialToAccountCode: '',
    initialReason: '',
  },
)

const emit = defineEmits<{
  (e: 'update:show', value: boolean): void
  (e: 'success', entry: Entry): void
}>()

const message = useMessage()
const saving = ref(false)
const loadingOptions = ref(false)
const localAccounts = ref<LedgerAccountOption[]>([])
const partners = ref<AuxiliaryItem[]>([])

const fromAccountCode = ref<string>('')
const toAccountCode = ref<string>('')
const fromDirection = ref<'debit' | 'credit'>('debit')
const fromPartnerId = ref<string | null>(null)
const toPartnerId = ref<string | null>(null)
const amount = ref<number | null>(null)
const occurDate = ref<string>(dayjs().format('YYYY-MM-DD'))
const reason = ref<string>('')
const postNow = ref<boolean>(true)

const effectiveAccounts = computed(() =>
  props.accounts && props.accounts.length > 0 ? props.accounts : localAccounts.value,
)

const selectableAccounts = computed(() =>
  effectiveAccounts.value
    .filter((a) => a.isLeaf && a.code !== '3103' && !a.code.startsWith('3104'))
    .sort((a, b) => a.code.localeCompare(b.code)),
)

const accountOptions = computed(() =>
  selectableAccounts.value.map((a) => ({
    label: `${a.code} ${a.name}`,
    value: a.code,
  })),
)

const accountMap = computed(() => {
  const map = new Map<string, LedgerAccountOption>()
  for (const a of effectiveAccounts.value) map.set(a.code, a)
  return map
})

function accountSupportsPartner(code: string): boolean {
  if (!code) return false
  const hit = accountMap.value.get(code)
  if (hit && Array.isArray(hit.auxiliaryKinds)) {
    return hit.auxiliaryKinds.includes('partner')
  }
  return PARTNER_PREFIXES.some((prefix) => code.startsWith(prefix))
}

const fromSupportsPartner = computed(() => accountSupportsPartner(fromAccountCode.value))
const toSupportsPartner = computed(() => accountSupportsPartner(toAccountCode.value))

const partnerOptions = computed(() => {
  const base = partners.value.map((p) => ({
    label: p.code ? `${p.code} ${p.name}` : p.name,
    value: p.id,
    name: p.name,
  }))
  if (
    props.initialFromPartnerId
    && !base.some((p) => p.value === props.initialFromPartnerId)
  ) {
    base.unshift({
      label: props.initialFromPartnerName || props.initialFromPartnerId,
      value: props.initialFromPartnerId,
      name: props.initialFromPartnerName || props.initialFromPartnerId,
    })
  }
  return base
})

const partnerNameMap = computed(() => {
  const map = new Map<string, string>()
  for (const p of partnerOptions.value) map.set(p.value, p.name)
  return map
})

function defaultDateForMonth(month?: string): string {
  const clean = String(month || '').trim()
  if (/^\d{4}-(0[1-9]|1[0-2])$/.test(clean) && clean !== getCurrentMonth()) {
    return dayjs(`${clean}-01`).endOf('month').format('YYYY-MM-DD')
  }
  return dayjs().format('YYYY-MM-DD')
}

async function ensureOptionsLoaded() {
  loadingOptions.value = true
  try {
    const tasks: Promise<unknown>[] = []
    if (effectiveAccounts.value.length === 0) {
      tasks.push(
        getLedgerAccounts().then((res) => {
          localAccounts.value = res.accounts || []
        }),
      )
    }
    if (partners.value.length === 0) {
      tasks.push(
        listAuxiliary('partner', { pageSize: 200 }).then((res) => {
          partners.value = res.items || []
        }),
      )
    }
    await Promise.all(tasks)
  } catch {
    // 选项加载失败时由用户触发重试或报错
  } finally {
    loadingOptions.value = false
  }
}

function hydrateFromProps() {
  fromAccountCode.value = props.initialFromAccountCode || ''
  toAccountCode.value = props.initialToAccountCode || ''
  fromDirection.value = props.initialFromDirection || 'debit'
  fromPartnerId.value = props.initialFromPartnerId || null
  toPartnerId.value = null
  amount.value = props.initialAmount && props.initialAmount > 0 ? Number(props.initialAmount) : null
  occurDate.value = defaultDateForMonth(props.initialMonth)
  reason.value = props.initialReason || ''
  postNow.value = true
}

watch(
  () => props.show,
  (visible) => {
    if (!visible) return
    hydrateFromProps()
    void ensureOptionsLoaded()
  },
  { immediate: true },
)

watch(fromAccountCode, (code) => {
  if (!accountSupportsPartner(code)) fromPartnerId.value = null
})

watch(toAccountCode, (code) => {
  if (!accountSupportsPartner(code)) toPartnerId.value = null
})

const isSameTarget = computed(() => {
  if (!fromAccountCode.value || !toAccountCode.value) return false
  if (fromAccountCode.value !== toAccountCode.value) return false
  return (fromPartnerId.value || '') === (toPartnerId.value || '')
})

const canSubmit = computed(() =>
  Boolean(
    fromAccountCode.value
    && toAccountCode.value
    && !isSameTarget.value
    && amount.value !== null
    && Number(amount.value) > 0
    && occurDate.value,
  ),
)

const previewLines = computed(() => {
  const fromLabel = accountMap.value.get(fromAccountCode.value)
  const toLabel = accountMap.value.get(toAccountCode.value)
  const fromText = fromAccountCode.value
    ? `${fromAccountCode.value} ${fromLabel?.name || ''}`.trim()
    : '请选择转出科目'
  const toText = toAccountCode.value
    ? `${toAccountCode.value} ${toLabel?.name || ''}`.trim()
    : '请选择转入科目'
  const fromPartnerText = fromSupportsPartner.value && fromPartnerId.value
    ? partnerNameMap.value.get(fromPartnerId.value) || ''
    : ''
  const toPartnerText = toSupportsPartner.value && toPartnerId.value
    ? partnerNameMap.value.get(toPartnerId.value) || ''
    : ''
  const fromLine = { accountText: fromText, partnerText: fromPartnerText }
  const toLine = { accountText: toText, partnerText: toPartnerText }
  const debitLine = fromDirection.value === 'debit' ? toLine : fromLine
  const creditLine = fromDirection.value === 'debit' ? fromLine : toLine
  return { debitLine, creditLine }
})

async function handleSubmit() {
  if (!canSubmit.value || saving.value) return
  saving.value = true
  try {
    const res = await createReclassification({
      fromAccountCode: fromAccountCode.value,
      toAccountCode: toAccountCode.value,
      amount: Number(amount.value),
      occurDate: occurDate.value,
      fromDirection: fromDirection.value,
      fromPartnerId: fromSupportsPartner.value ? fromPartnerId.value : null,
      toPartnerId: toSupportsPartner.value ? toPartnerId.value : null,
      reason: reason.value.trim(),
      postNow: postNow.value,
    })
    const status = res.entry?.voucherStatus
    if (status === 'posted') {
      message.success('已生成并过账重分类凭证')
    } else if (status === 'pending_review') {
      message.success('已生成重分类凭证并提交复核，通过后生效')
    } else {
      message.success('已保存重分类凭证草稿')
    }
    emit('success', res.entry)
    emit('update:show', false)
  } catch (err) {
    reportErrorToast(message, err, '生成重分类凭证失败')
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <NModal
    :show="show"
    preset="card"
    title="科目重分类（调账凭证）"
    :style="{ width: '580px', maxWidth: '94vw' }"
    :mask-closable="!saving"
    @update:show="(val) => emit('update:show', val)"
  >
    <p class="reclass-intro">
      在不改动期初凭证的前提下，于开放期间生成一借一贷重分类凭证（例如将误挂在应收/其他应收的「支付宝账户」调至「1012002 支付宝待结算」）。
    </p>

    <NForm label-placement="left" label-width="96" size="small">
      <NFormItem label="原余额方向">
        <NRadioGroup v-model:value="fromDirection" size="small">
          <NRadioButton value="debit">借方余额（从原科目贷方转出）</NRadioButton>
          <NRadioButton value="credit">贷方余额（从原科目借方转出）</NRadioButton>
        </NRadioGroup>
      </NFormItem>

      <NFormItem label="转出科目" required>
        <NSelect
          v-model:value="fromAccountCode"
          :options="accountOptions"
          :loading="loadingOptions"
          filterable
          placeholder="搜索并选择原挂账科目，如 1122 / 122199"
        />
      </NFormItem>

      <NFormItem v-if="fromSupportsPartner" label="转出往来单位">
        <NSelect
          v-model:value="fromPartnerId"
          :options="partnerOptions"
          :loading="loadingOptions"
          filterable
          clearable
          placeholder="选择要冲减的往来单位（如：支付宝账户）"
        />
      </NFormItem>

      <NFormItem label="转入科目" required>
        <NSelect
          v-model:value="toAccountCode"
          :options="accountOptions"
          :loading="loadingOptions"
          filterable
          placeholder="搜索并选择目标科目，如 1012002 支付宝待结算"
        />
      </NFormItem>

      <NFormItem v-if="toSupportsPartner" label="转入往来单位">
        <NSelect
          v-model:value="toPartnerId"
          :options="partnerOptions"
          :loading="loadingOptions"
          filterable
          clearable
          placeholder="若转入往来科目，可指定新往来单位（选填）"
        />
      </NFormItem>

      <div class="reclass-row-2">
        <NFormItem label="重分类金额" required>
          <NInputNumber
            v-model:value="amount"
            :min="0.01"
            :precision="2"
            :show-button="false"
            placeholder="0.00"
            style="width: 100%;"
          />
        </NFormItem>

        <NFormItem label="调账日期" required>
          <NDatePicker
            v-model:formatted-value="occurDate"
            type="date"
            value-format="yyyy-MM-dd"
            fast-month-select
            style="width: 100%;"
          />
        </NFormItem>
      </div>

      <NFormItem label="摘要说明">
        <NInput
          v-model:value="reason"
          placeholder="选填，例如：期初支付宝余额调入 1012002"
        />
      </NFormItem>

      <NFormItem label="过账方式">
        <div class="post-now-row">
          <NSwitch v-model:value="postNow" size="small" />
          <span class="post-now-hint">立即过账（账簿与往来余额表即刻生效）</span>
        </div>
      </NFormItem>
    </NForm>

    <div class="reclass-preview" aria-label="凭证分录预览">
      <div class="preview-title">分录预览</div>
      <div class="preview-line">
        <span class="preview-dir is-debit">借</span>
        <span class="preview-acct">
          {{ previewLines.debitLine.accountText }}
          <span v-if="previewLines.debitLine.partnerText" class="preview-partner">
            [往来单位: {{ previewLines.debitLine.partnerText }}]
          </span>
        </span>
        <span class="preview-amt tabular">{{ formatMoney(Number(amount || 0)) }}</span>
      </div>
      <div class="preview-line">
        <span class="preview-dir is-credit">贷</span>
        <span class="preview-acct">
          {{ previewLines.creditLine.accountText }}
          <span v-if="previewLines.creditLine.partnerText" class="preview-partner">
            [往来单位: {{ previewLines.creditLine.partnerText }}]
          </span>
        </span>
        <span class="preview-amt tabular">{{ formatMoney(Number(amount || 0)) }}</span>
      </div>
      <div v-if="isSameTarget" class="preview-error">
        转出与转入科目及往来单位完全相同，请调整后再提交。
      </div>
    </div>

    <template #footer>
      <NSpace justify="end">
        <NButton size="small" :disabled="saving" @click="emit('update:show', false)">取消</NButton>
        <NButton
          size="small"
          type="primary"
          :loading="saving"
          :disabled="!canSubmit"
          @click="handleSubmit"
        >
          确认生成凭证
        </NButton>
      </NSpace>
    </template>
  </NModal>
</template>

<style scoped>
.reclass-intro {
  margin: 0 0 14px;
  font-size: 12px;
  line-height: 1.6;
  color: var(--solo-text-muted);
}

.reclass-row-2 {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 12px;
}

.post-now-row {
  display: flex;
  align-items: center;
  gap: 8px;
}

.post-now-hint {
  font-size: 12px;
  color: var(--solo-text-muted);
}

.reclass-preview {
  margin-top: 4px;
  padding: 10px 12px;
  background: var(--solo-bg-soft);
  border: 1px solid var(--solo-border);
  border-radius: var(--solo-radius, 8px);
}

.preview-title {
  margin-bottom: 6px;
  font-size: 12px;
  font-weight: 600;
  color: var(--solo-text-secondary);
}

.preview-line {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 4px 0;
  font-size: 13px;
}

.preview-dir {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 22px;
  height: 22px;
  border-radius: var(--solo-radius-sm, 4px);
  font-size: 11px;
  font-weight: 600;
  flex-shrink: 0;
}

.preview-dir.is-debit {
  background: var(--solo-bg-blue-soft);
  color: var(--solo-primary);
}

.preview-dir.is-credit {
  background: var(--solo-income-bg);
  color: var(--solo-income);
}

.preview-acct {
  flex: 1;
  min-width: 0;
  color: var(--solo-text-primary);
}

.preview-partner {
  margin-left: 6px;
  font-size: 12px;
  color: var(--solo-primary);
}

.preview-amt {
  font-weight: 600;
  color: var(--solo-text-primary);
  font-variant-numeric: tabular-nums;
}

.preview-error {
  margin-top: 6px;
  font-size: 12px;
  color: var(--solo-expense);
}
</style>
