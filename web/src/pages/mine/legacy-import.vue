<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { reportErrorToast } from '@/utils/errorPresenter'
import {
  NAlert, NButton, NCard, NCheckbox, NFormItem, NInput, NModal, NSelect, NSpin, NTabPane, NTabs, useMessage,
} from 'naive-ui'
import * as XLSX from 'xlsx'
import apiClient from '@/api/client'
import { requestStepUp } from '@/api/auth'
import { maskPhone, sendVerificationCode } from '@/utils/verificationCode'
import {
  confirmLegacyBalance, confirmLegacyVouchers, parseLegacyBalance, parseLegacyVouchers,
} from '@/api/legacy'
import type { BalanceParseResponse, MappingSuggestion, ParseIssue, VoucherParseResponse } from '@/api/legacy'
import { SoloMonthPicker } from '@/components/ui'
import { formatMoney } from '@/utils/format'
import { saveWorkbook } from '@/utils/export'
import {
  checkOpeningPeriod,
  describeExpectedPeriod,
  detectStatementPeriod,
  expectedOpeningPeriod,
  sheetToRows,
  type StatementPeriod,
} from '@/utils/openingBalanceImport'
import { companyInception, openingCutoffOptions } from '@/utils/openingPeriod'
import { useAuthStore } from '@/stores/auth'

type Mode = 'balance' | 'voucher'

const props = withDefaults(defineProps<{ embedded?: boolean }>(), { embedded: false })
const emit = defineEmits<{ imported: [] }>()

const router = useRouter()
const message = useMessage()
const authStore = useAuthStore()

/** 公司信息里的启用日期（账套从这天开始记账），用来确定源表最早可接受起期 */
function companyStartDate(): string {
  const company = authStore.companies.find(
    (item) => item.company_id === authStore.currentCompanyId,
  )
  return String(company?.startDate || '')
}

/** 营业执照成立日期；未填时为空，调用方回退到启用日期 */
function companyIncorporationDate(): string {
  const company = authStore.companies.find(
    (item) => item.company_id === authStore.currentCompanyId,
  )
  return String(company?.incorporationDate || '')
}

const mode = ref<Mode>('balance')
const fileName = ref('')
const rawRows = ref<Record<string, unknown>[]>([])
const parsing = ref(false)
const confirming = ref(false)
const balanceResult = ref<BalanceParseResponse | null>(null)
const voucherResult = ref<VoucherParseResponse | null>(null)
const fiscalYear = ref(new Date().getFullYear())
const startPeriod = ref<string | null>(null)
const postDirectly = ref(false)
const mappingOverrides = ref<Record<string, string>>({})
const accountOptions = ref<{ label: string; value: string }[]>([])

// 余额表的报表期间：与建账月比对，不符时不允许直接生成期初凭证
const statementPeriod = ref<StatementPeriod | null>(null)
const manualPeriod = ref<StatementPeriod | null>(null)
const cutoffMonth = ref('')
const periodChecked = ref(false)

const stepUpVisible = ref(false)
const boundPhone = computed(() => String(authStore.user?.phone || '').trim())
const code = ref('')
const bizId = ref('')
const sendingCode = ref(false)

const parsed = computed(() => (mode.value === 'balance' ? balanceResult.value : voucherResult.value))
const issues = computed<ParseIssue[]>(() => parsed.value?.errors || [])
const warnings = computed<ParseIssue[]>(() => parsed.value?.warnings || [])
const suggestions = computed<MappingSuggestion[]>(() => parsed.value?.suggestions || [])

const balanceTotals = computed(() => (mode.value === 'balance' ? balanceResult.value?.totals : null))
const voucherTotals = computed(() => (mode.value === 'voucher' ? voucherResult.value?.totals : null))

/** 生效的建账年月：启用期间优先，未填则与后端默认一致落到当年 1 月 */
const effectiveStart = computed(() => {
  const match = /^(\d{4})-(\d{2})$/.exec(String(startPeriod.value || ''))
  if (match) return { year: Number(match[1]), month: match[2] }
  return { year: fiscalYear.value, month: '01' }
})

const expectedPeriod = computed(() =>
  expectedOpeningPeriod(
    effectiveStart.value.year,
    effectiveStart.value.month,
    companyStartDate(),
    companyIncorporationDate(),
  ),
)
const expectedPeriodLabel = computed(() => describeExpectedPeriod(expectedPeriod.value))
const zeroOpening = computed(() => expectedPeriod.value.zeroOpening)
const hasIncorporationDate = computed(() => Boolean(companyIncorporationDate()))
const inceptionLabel = computed(() => {
  const inception = companyInception(companyIncorporationDate() || companyStartDate())
  return inception ? `${inception.year}-${String(inception.month).padStart(2, '0')}` : ''
})
const zeroOpeningHint = computed(() => {
  const book = `${effectiveStart.value.year}-${effectiveStart.value.month}`
  if (hasIncorporationDate.value) {
    return `公司 ${inceptionLabel.value} 成立，${book} 启用无需期初余额；直接录入业务，或把启用月改到有历史账的月份。`
  }
  return `账套 ${book} 启用，无需期初余额；直接录入业务。若公司成立早于启用月，请先到「主体管理」补填公司成立日期。`
})

const periodCheck = computed(() => {
  if (mode.value !== 'balance' || !periodChecked.value) return null
  // 表头期间优先：手选截止月只能给「识别不到期间」的表兜底
  return checkOpeningPeriod(
    statementPeriod.value ?? manualPeriod.value,
    effectiveStart.value.year,
    effectiveStart.value.month,
    companyStartDate(),
    companyIncorporationDate(),
  )
})

const periodBlocked = computed(() => Boolean(periodCheck.value && !periodCheck.value.ok))

/** 起期与应有起期一致时，「本期发生额」才可以当本年累计传给后端解析 */
const movementAsYtd = computed(() => {
  const period = statementPeriod.value ?? manualPeriod.value
  return Boolean(
    period &&
    !zeroOpening.value &&
    period.startYear === expectedPeriod.value.startYear &&
    period.startMonth === expectedPeriod.value.startMonth,
  )
})

const cutoffOptions = computed(() =>
  openingCutoffOptions(expectedPeriod.value).map(value => ({ label: value, value })),
)

function defaultCutoff(): string {
  if (expectedPeriod.value.zeroOpening) return ''
  return `${expectedPeriod.value.endYear}-${String(expectedPeriod.value.endMonth).padStart(2, '0')}`
}

function applyCutoff() {
  // 表头已识别出期间就不允许手选覆盖，否则错月份的表也能通过
  if (statementPeriod.value) return
  if (!cutoffMonth.value) {
    manualPeriod.value = null
    return
  }
  const expected = expectedPeriod.value
  if (expected.zeroOpening) return
  const [year, month] = cutoffMonth.value.split('-').map(Number)
  manualPeriod.value = {
    startYear: expected.startYear,
    startMonth: expected.startMonth,
    endYear: year,
    endMonth: month,
    label: `手动选择截止 ${cutoffMonth.value}`,
  }
  // 手选截止月后可能才开始认得「本期发生额=本年累计」，重新解析一次
  void runParse()
}

function downloadTemplate() {
  const headers = mode.value === 'balance'
    ? ['科目编码', '科目名称', '方向', '期初余额(借)', '期初余额(贷)', '年初余额', '本年累计借方', '本年累计贷方', '往来单位']
    : ['凭证号', '日期', '摘要', '科目编码', '科目名称', '借方金额', '贷方金额', '数量', '单价', '单位', '往来单位', '部门', '项目']
  const worksheet = XLSX.utils.aoa_to_sheet([headers])
  worksheet['!cols'] = headers.map(() => ({ wch: 16 }))
  const workbook = XLSX.utils.book_new()
  XLSX.utils.book_append_sheet(workbook, worksheet, mode.value === 'balance' ? '科目余额表' : '凭证分录')
  saveWorkbook(workbook, mode.value === 'balance' ? '科目余额表导入模板.xlsx' : '凭证分录导入模板.xlsx')
}

async function onFilePicked(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  if (!file) return
  fileName.value = file.name
  try {
    const buffer = await file.arrayBuffer()
    const workbook = XLSX.read(buffer, { type: 'array' })
    const sheet = workbook.Sheets[workbook.SheetNames[0]]
    // 第三方导出前几行常是标题/期间/单位，表头可能是双层合并单元格；
    // 直接 sheet_to_json 会把标题行当表头，79 行数据全变成 __EMPTY_*。
    rawRows.value = sheetToRows(sheet, { raw: false })
    if (rawRows.value.length === 0) {
      message.warning('文件里没有数据行')
      return
    }
    statementPeriod.value = mode.value === 'balance' ? detectStatementPeriod(sheet) : null
    manualPeriod.value = null
    periodChecked.value = mode.value === 'balance'
    cutoffMonth.value = defaultCutoff()
    await runParse()
  } catch {
    message.error('无法读取该文件，请确认是 Excel（.xlsx/.xls）')
  } finally {
    input.value = ''
  }
}

/** 旧账后端解析器只认「本年累计」；起期确认后把「本期发生额」映射成累计列 */
function balanceRowsForBackend(): Record<string, unknown>[] {
  if (mode.value !== 'balance' || !movementAsYtd.value) return rawRows.value
  return rawRows.value.map(row => {
    const out = { ...row }
    for (const [key, value] of Object.entries(row)) {
      if (key.includes('本期发生额借方')) out['本年累计借方'] = value
      if (key.includes('本期发生额贷方')) out['本年累计贷方'] = value
    }
    return out
  })
}

async function runParse() {
  if (rawRows.value.length === 0) return
  parsing.value = true
  try {
    const mapping = Object.keys(mappingOverrides.value).length > 0 ? mappingOverrides.value : undefined
    if (mode.value === 'balance') {
      balanceResult.value = await parseLegacyBalance(balanceRowsForBackend(), mapping)
      voucherResult.value = null
    } else {
      voucherResult.value = await parseLegacyVouchers(rawRows.value, mapping)
      balanceResult.value = null
    }
  } catch {
    message.error('解析失败，请检查文件格式')
  } finally {
    parsing.value = false
  }
}

async function applyMapping() {
  if (!parsed.value) return
  const merged = { ...(parsed.value.mapping || {}), ...mappingOverrides.value }
  mappingOverrides.value = merged
  await runParse()
  message.success('已按映射重新校验')
}

function reset() {
  rawRows.value = []
  fileName.value = ''
  balanceResult.value = null
  voucherResult.value = null
  mappingOverrides.value = {}
  postDirectly.value = false
  statementPeriod.value = null
  manualPeriod.value = null
  cutoffMonth.value = ''
  periodChecked.value = false
}

function transferToOpening() {
  if (!balanceResult.value || balanceResult.value.valid.length === 0) return
  const payload = {
    items: balanceResult.value.valid,
    ytdItems: balanceResult.value.valid
      .filter((it: any) => parseFloat(it.ytdDebit || 0) > 0 || parseFloat(it.ytdCredit || 0) > 0)
      .map((it: any) => ({
        accountCode: it.accountCode,
        accountName: it.accountName,
        debitBalance: it.ytdDebit,
        creditBalance: it.ytdCredit,
      })),
    fiscalYear: fiscalYear.value,
    startPeriod: startPeriod.value,
  }
  sessionStorage.setItem('solobooks:pending_opening_import', JSON.stringify(payload))
  message.success('已将解析数据带入期初草稿，正在前往期初设置...')
  emit('imported')
  if (!props.embedded) {
    router.push('/mine/opening')
  }
}

async function startConfirm() {
  if (!parsed.value) return
  if (issues.value.length > 0) {
    message.warning(`还有 ${issues.value.length} 行未通过校验，请先修正或排除后再导入`)
    return
  }
  if (mode.value === 'balance') {
    stepUpVisible.value = true
    return
  }
  await confirmVouchers()
}

async function confirmVouchers() {
  if (!voucherResult.value) return
  confirming.value = true
  try {
    const result = await confirmLegacyVouchers({
      vouchers: voucherResult.value.valid,
      post: postDirectly.value,
      mapping: Object.keys(mappingOverrides.value).length > 0 ? mappingOverrides.value : undefined,
    })
    const skipped = result.skipped.length ? `，跳过 ${result.skipped.length} 张（已导入过）` : ''
    message.success(`已导入 ${result.imported} 张凭证${result.posted ? `，过账 ${result.posted} 张` : '（待审）'}${skipped}`)
    router.push('/vouchers')
  } catch (error: unknown) {
    reportErrorToast(message, error, '导入失败')
  } finally {
    confirming.value = false
  }
}

async function sendCode() {
  sendingCode.value = true
  try {
    const outcome = await sendVerificationCode(
      message,
      boundPhone.value,
      '当前账号尚未绑定手机号，请先前往个人设置绑定',
    )
    if (outcome.ok) bizId.value = outcome.bizId
  } finally {
    sendingCode.value = false
  }
}

async function confirmBalanceWithStepUp() {
  if (!balanceResult.value) return
  if (!boundPhone.value) {
    message.warning('当前账号尚未绑定手机号，请先前往个人设置绑定')
    return
  }
  if (!code.value.trim()) {
    message.warning('请输入短信验证码')
    return
  }
  confirming.value = true
  try {
    const auth = await requestStepUp({
      action: 'adjust_opening_balance',
      phone: boundPhone.value,
      code: code.value.trim(),
      bizId: bizId.value || undefined,
    })
    await confirmLegacyBalance(
      {
        items: balanceResult.value.valid,
        fiscal_year: fiscalYear.value,
        start_period: startPeriod.value || undefined,
        mapping: Object.keys(mappingOverrides.value).length > 0 ? mappingOverrides.value : undefined,
      },
      auth.stepUpToken,
    )
    stepUpVisible.value = false
    message.success('期初余额已导入并生成期初凭证')
    emit('imported')
    if (!props.embedded) {
      router.push('/mine/opening')
    }
  } catch (error: unknown) {
    reportErrorToast(message, error, '导入失败')
  } finally {
    confirming.value = false
  }
}

async function loadAccounts() {
  try {
    const data: any = await apiClient.get('/api/ledger/accounts')
    accountOptions.value = (data.accounts || []).map((item: any) => ({
      label: `${item.code} ${item.name}`,
      value: item.code,
    }))
  } catch {
    accountOptions.value = []
  }
}

onMounted(loadAccounts)
</script>

<template>
  <div class="report-container">
    <div class="report-header">
      <div class="report-header-left">
        <NButton v-if="!props.embedded" text class="report-back-btn" @click="router.push('/mine')">
          <template #icon><i class="ri-arrow-left-line" /></template>
          返回设置
        </NButton>
        <div class="report-title-section">
          <h2>旧账导入</h2>
          <p class="report-subtitle">从金蝶 / 用友 / 柠檬云等迁移：支持凭证分录批量导入历史流水，或将科目余额表快速转入期初</p>
        </div>
      </div>
      <div class="report-header-right">
        <NButton secondary @click="downloadTemplate">
          <template #icon><i class="ri-file-download-line" /></template>
          下载模板
        </NButton>
      </div>
    </div>

    <NTabs v-model:value="mode" type="line" animated :disabled="rawRows.length > 0" @update:value="reset">
      <NTabPane name="balance" tab="科目余额表 → 期初" />
      <NTabPane name="voucher" tab="凭证分录 → 历史凭证" />
    </NTabs>

    <NAlert v-if="mode === 'balance'" type="info" :bordered="false" class="hint-alert">
      科目余额表导入将作为期初建账凭证。建议优先前往<b>「期初设置」</b>直接维护或导入（支持试算平衡、固定资产对账与年中损益校验）；在此处解析后，您也可以点击<b>「带入期初设置细调」</b>一键前往核算。
    </NAlert>
    <NAlert v-else type="info" :bordered="false" class="hint-alert">
      凭证导入默认生成<b>草稿待审</b>凭证，逐张校验借贷平衡；同一批次重复导入会自动跳过，原凭证号会保留。
    </NAlert>

    <!-- 上传 -->
    <NCard v-if="rawRows.length === 0" :bordered="false" class="report-card upload-card">
      <div class="upload-inner">
        <i class="ri-upload-cloud-2-line upload-icon" />
        <p class="upload-title">选择 Excel 文件（.xlsx / .xls）</p>
        <p class="upload-sub">列名支持常见中文表头；识别不到的科目会在预览页给出匹配建议</p>
        <label class="upload-button">
          选择文件
          <input type="file" accept=".xlsx,.xls" @change="onFilePicked" />
        </label>
      </div>
    </NCard>

    <!-- 预览 -->
    <template v-else>
      <NCard :bordered="false" class="report-card mb-4">
        <div class="file-row">
          <span class="file-name"><i class="ri-file-excel-2-line" /> {{ fileName }}</span>
          <span class="file-meta">共 {{ rawRows.length }} 行</span>
          <NButton size="small" text @click="reset">重新选择</NButton>
        </div>
      </NCard>

      <NSpin :show="parsing">
        <div class="stat-row">
          <NCard :bordered="false" class="stat-card">
            <span class="stat-label">校验通过</span>
            <span class="stat-value ok">{{ mode === 'balance' ? balanceTotals?.count : voucherTotals?.vouchers }} {{ mode === 'balance' ? '个科目' : '张凭证' }}</span>
          </NCard>
          <NCard :bordered="false" class="stat-card">
            <span class="stat-label">未通过</span>
            <span class="stat-value" :class="{ bad: issues.length > 0 }">{{ issues.length }} 行</span>
          </NCard>
          <NCard v-if="mode === 'balance'" :bordered="false" class="stat-card">
            <span class="stat-label">借贷合计</span>
            <span class="stat-value" :class="{ bad: !balanceTotals?.balanced }">
              {{ formatMoney(Number(balanceTotals?.debit || 0)) }} / {{ formatMoney(Number(balanceTotals?.credit || 0)) }}
            </span>
          </NCard>
          <NCard v-else :bordered="false" class="stat-card">
            <span class="stat-label">分录行数</span>
            <span class="stat-value">{{ voucherTotals?.lines || 0 }}</span>
          </NCard>
        </div>

        <NAlert v-if="issues.length > 0" type="error" :bordered="false" class="mb-4">
          <div class="alert-title">以下行未通过校验（逐行说明原因）</div>
          <ul class="issue-list">
            <li v-for="(issue, index) in issues.slice(0, 50)" :key="index">第 {{ issue.row }} 行：{{ issue.reason }}</li>
          </ul>
          <div v-if="issues.length > 50" class="issue-more">还有 {{ issues.length - 50 }} 行未显示</div>
        </NAlert>

        <NAlert v-if="warnings.length > 0" type="warning" :bordered="false" class="mb-4">
          <div class="alert-title">提醒</div>
          <ul class="issue-list">
            <li v-for="(warning, index) in warnings.slice(0, 20)" :key="index">第 {{ warning.row }} 行：{{ warning.reason }}</li>
          </ul>
        </NAlert>

        <!-- 科目映射 -->
        <NCard v-if="suggestions.length > 0" :bordered="false" class="report-card mb-4">
          <div class="section-head">
            <span class="section-title">科目映射</span>
            <span class="section-sub">按名称预填了建议，逐条确认后点「应用映射并重新校验」；映射会记住，下次导入同账套直接复用</span>
          </div>
          <table class="report-table">
            <thead>
              <tr>
                <th style="width: 80px;">行号</th>
                <th style="width: 160px;">来源编码</th>
                <th>来源名称</th>
                <th style="width: 320px;">映射到本账套科目</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="item in suggestions" :key="item.row">
                <td>{{ item.row }}</td>
                <td class="mono">{{ item.sourceCode || '—' }}</td>
                <td>{{ item.sourceName || '—' }}</td>
                <td>
                  <NSelect
                    v-model:value="mappingOverrides[item.sourceCode || item.sourceName]"
                    :options="accountOptions"
                    filterable
                    clearable
                    :placeholder="item.suggestedCode ? `建议 ${item.suggestedCode}` : '选择科目'"
                    size="small"
                  />
                </td>
              </tr>
            </tbody>
          </table>
          <div class="mapping-actions">
            <NButton size="small" type="primary" secondary @click="applyMapping">应用映射并重新校验</NButton>
          </div>
        </NCard>

        <!-- 通过的数据 -->
        <NCard :bordered="false" class="report-card">
          <div class="section-head">
            <span class="section-title">待导入数据预览</span>
            <span class="section-sub">仅显示前 30 条</span>
          </div>
          <table v-if="mode === 'balance'" class="report-table">
            <thead>
              <tr>
                <th style="width: 120px;">科目编码</th>
                <th>科目名称</th>
                <th style="width: 140px; text-align: right;">期初借方</th>
                <th style="width: 140px; text-align: right;">期初贷方</th>
                <th style="width: 140px; text-align: right;">本年累计借</th>
                <th style="width: 140px; text-align: right;">本年累计贷</th>
                <th style="width: 160px;">往来单位</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="row in balanceResult?.valid.slice(0, 30) || []" :key="row.row">
                <td class="mono">{{ row.accountCode }}</td>
                <td>{{ row.accountName }}</td>
                <td class="amount-cell">{{ formatMoney(Number(row.debitBalance)) }}</td>
                <td class="amount-cell">{{ formatMoney(Number(row.creditBalance)) }}</td>
                <td class="amount-cell">{{ formatMoney(Number(row.ytdDebit)) }}</td>
                <td class="amount-cell">{{ formatMoney(Number(row.ytdCredit)) }}</td>
                <td>{{ row.partnerName || '—' }}</td>
              </tr>
            </tbody>
          </table>
          <table v-else class="report-table">
            <thead>
              <tr>
                <th style="width: 110px;">凭证号</th>
                <th style="width: 110px;">日期</th>
                <th>摘要</th>
                <th style="width: 90px; text-align: right;">分录</th>
                <th style="width: 140px; text-align: right;">金额</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="row in voucherResult?.valid.slice(0, 30) || []" :key="row.key">
                <td class="mono">{{ row.voucherNo || '—' }}</td>
                <td>{{ row.date }}</td>
                <td>{{ row.summary }}</td>
                <td class="amount-cell">{{ row.lines.length }}</td>
                <td class="amount-cell">{{ formatMoney(Number(row.debitTotal)) }}</td>
              </tr>
            </tbody>
          </table>
        </NCard>

        <!-- 确认区 -->
        <NCard :bordered="false" class="report-card confirm-card">
          <div v-if="mode === 'balance'" class="confirm-row">
            <NFormItem label="会计年度" label-placement="left" :show-feedback="false">
              <NInput :value="String(fiscalYear)" style="width: 110px;" @update:value="(value: string) => (fiscalYear = Number(value) || fiscalYear)" />
            </NFormItem>
            <NFormItem label="启用期间" label-placement="left" :show-feedback="false">
              <SoloMonthPicker v-model:value="startPeriod" clearable style="width: 140px;" />
            </NFormItem>
            <span class="confirm-hint">可先带入期初设置细调，或直接验证生成期初凭证</span>
            <NButton secondary type="primary" :disabled="issues.length > 0 || periodBlocked" @click="transferToOpening">
              带入期初设置细调
            </NButton>
            <NButton type="primary" :loading="confirming" :disabled="issues.length > 0 || periodBlocked" @click="startConfirm">直接验证并导入</NButton>
          </div>
          <div v-else class="confirm-row">
            <NCheckbox v-model:checked="postDirectly">导入后直接过账（默认生成草稿待审）</NCheckbox>
            <NButton type="primary" :loading="confirming" :disabled="issues.length > 0" @click="startConfirm">
              确认导入 {{ voucherTotals?.vouchers || 0 }} 张凭证
            </NButton>
          </div>

          <div v-if="mode === 'balance' && periodCheck" class="period-status">
            <NAlert :type="periodCheck.ok ? 'success' : zeroOpening ? 'info' : 'error'" :bordered="false">
              <template v-if="periodCheck.ok">
                表格期间已确认（{{ (manualPeriod ?? statementPeriod)?.label || '按账套建账期间' }}）：资产负债取期末余额，损益取本年累计发生额。
              </template>
              <template v-else>
                <div>{{ periodCheck.message }}</div>
                <div v-if="!statementPeriod && cutoffOptions.length > 0" class="period-cutoff-row">
                  <span>这份表截止到：</span>
                  <NSelect
                    v-model:value="cutoffMonth"
                    :options="cutoffOptions"
                    size="small"
                    style="width: 130px;"
                    @update:value="applyCutoff"
                  />
                </div>
                <div v-if="zeroOpening" class="period-help">
                  {{ zeroOpeningHint }}
                </div>
                <div v-else class="period-help">
                  建账期间 {{ effectiveStart.year }}-{{ effectiveStart.month }} 需要 {{ expectedPeriodLabel }} 的科目余额表。
                </div>
              </template>
            </NAlert>
          </div>
        </NCard>
      </NSpin>
    </template>

    <NModal v-model:show="stepUpVisible" preset="card" title="短信二次验证" style="max-width: 420px;">
      <p class="stepup-hint">期初凭证写入后不可直接修改，需要短信验证确认是本人操作。</p>
      <NFormItem label="已绑定手机号">
        <div v-if="boundPhone" class="bound-phone-pill">
          <i class="ri-smartphone-line" aria-hidden="true" />
          <span class="bound-phone-num">{{ maskPhone(boundPhone) }}</span>
          <span class="bound-phone-tag">当前账号自动带入</span>
        </div>
        <div v-else class="bound-phone-missing">
          当前账号尚未绑定手机号，请先前往「我的」绑定手机号后再操作。
        </div>
      </NFormItem>
      <NFormItem label="验证码">
        <div class="code-row">
          <NInput v-model:value="code" placeholder="6 位验证码" :disabled="!boundPhone" />
          <NButton :loading="sendingCode" :disabled="!boundPhone || sendingCode" @click="sendCode">
            获取验证码
          </NButton>
        </div>
      </NFormItem>
      <template #footer>
        <div class="modal-footer">
          <NButton @click="stepUpVisible = false">取消</NButton>
          <NButton type="primary" :loading="confirming" :disabled="!boundPhone" @click="confirmBalanceWithStepUp">
            验证并导入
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
.hint-alert { margin: 12px 0 16px; }
.upload-card { padding: 8px; }
.upload-inner { display: flex; flex-direction: column; align-items: center; gap: 8px; padding: 48px 16px; }
.upload-icon { font-size: 44px; color: var(--solo-primary); }
.upload-title { margin: 0; font-size: 15px; font-weight: 600; }
.upload-sub { margin: 0; font-size: 12px; color: var(--solo-text-muted); }
.upload-button {
  margin-top: 8px;
  padding: 8px 20px;
  border-radius: 8px;
  background: var(--solo-primary);
  color: #fff;
  cursor: pointer;
  font-size: 13px;
}
.upload-button input { display: none; }
.file-row { display: flex; align-items: center; gap: 12px; }
.file-name { font-weight: 600; display: inline-flex; align-items: center; gap: 6px; }
.file-meta { font-size: 12px; color: var(--solo-text-muted); }
.stat-row { display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 12px; margin-bottom: 16px; }
.stat-card { display: flex; flex-direction: column; gap: 6px; }
.stat-label { font-size: 12px; color: var(--solo-text-muted); }
.stat-value { font-size: 18px; font-weight: 700; font-variant-numeric: tabular-nums; }
/* 这两行原来把 token 用反了：.ok 取 --solo-expense（兜底却是绿）、.bad 取
   --solo-income（兜底是红），结果"正常"显示红色、"异常"显示绿色。 */
.stat-value.ok { color: var(--solo-income); }
.stat-value.bad { color: var(--solo-expense); }
.alert-title { font-weight: 600; margin-bottom: 6px; }
.issue-list { margin: 0; padding-left: 18px; line-height: 1.8; font-size: 12.5px; }
.issue-more { margin-top: 6px; font-size: 12px; color: var(--solo-text-muted); }
.section-head { display: flex; align-items: baseline; gap: 10px; margin-bottom: 10px; }
.section-title { font-weight: 700; }
.section-sub { font-size: 12px; color: var(--solo-text-muted); }
.mapping-actions { margin-top: 12px; display: flex; justify-content: flex-end; }
.mono { font-variant-numeric: tabular-nums; }
.amount-cell { text-align: right; font-variant-numeric: tabular-nums; }
.confirm-card { margin-top: 16px; }
.confirm-row { display: flex; align-items: center; flex-wrap: wrap; gap: 12px; }
.confirm-row :deep(.n-form-item) { margin-bottom: 0; }
.confirm-hint { font-size: 12px; color: var(--solo-text-muted); margin-left: auto; }
.period-status { margin-top: 12px; }
.period-cutoff-row { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin-top: 8px; }
.period-help { margin-top: 6px; font-size: 12px; color: var(--solo-text-muted); }
.stepup-hint { font-size: 12.5px; color: var(--solo-text-muted); margin: 0 0 12px; }
.code-row { display: flex; gap: 8px; width: 100%; }
.modal-footer { display: flex; justify-content: flex-end; gap: 8px; }
.bound-phone-pill {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  padding: 7px 12px;
  border-radius: var(--solo-radius-control);
  border: 1px solid var(--solo-border-light);
  background: var(--solo-bg-soft);
  color: var(--solo-text-primary);
  font-size: 13.5px;
}
.bound-phone-pill i { color: var(--solo-primary); font-size: 15px; }
.bound-phone-num { font-weight: 600; font-variant-numeric: tabular-nums; }
.bound-phone-tag { margin-left: auto; font-size: 11.5px; color: var(--solo-text-muted); }
.bound-phone-missing { font-size: 12.5px; color: var(--solo-expense); line-height: 1.5; }
</style>
