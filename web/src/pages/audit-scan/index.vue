<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { computed, ref } from 'vue'
import { useRouter } from 'vue-router'
import { NButton, useMessage } from 'naive-ui'
import {
  detectBalanceFollowups,
  parseBalanceFileWithPreview,
  submitHealthScan,
  type BalanceFilePreview,
  type HealthScanReport,
} from '@/api/healthScan'
import { saveWorkpaperImage } from '@/utils/workpaperImage'

const router = useRouter()
const message = useMessage()

const currentMode = ref<'quiz' | 'balance'>('quiz')
const companyType = ref<string>('UNKNOWN')
const vatType = ref<'UNKNOWN' | 'SMALL_SCALE' | 'GENERAL'>('UNKNOWN')
const useAi = ref(true)
const loading = ref(false)
const report = ref<HealthScanReport | null>(null)
const reportError = ref('')
const workpaperEl = ref<HTMLElement | null>(null)
const savingImage = ref(false)
const reportSerial = ref('')

const vatTypes: { val: 'SMALL_SCALE' | 'GENERAL' | 'UNKNOWN'; label: string }[] = [
  { val: 'SMALL_SCALE', label: '小规模纳税人' },
  { val: 'GENERAL', label: '一般纳税人' },
  { val: 'UNKNOWN', label: '暂不确定' },
]

const companyTypes = [
  { val: 'OPC', label: '一人有限责任公司' },
  { val: 'LTD', label: '多股东公司' },
  { val: 'INDIVIDUAL', label: '个体工商户' },
  { val: 'SOLE_PROPRIETOR', label: '个人独资企业' },
  { val: 'UNKNOWN', label: '暂不确定' },
]

const isNonLtdSelected = computed(() =>
  companyType.value === 'INDIVIDUAL' || companyType.value === 'SOLE_PROPRIETOR',
)

interface QuizQuestion {
  key: string
  topic: string
  title: string
  why: string
  options: { val: string; label: string; hint?: string }[]
}

const quizQuestions = computed<QuizQuestion[]>(() => {
  const nonLtd = isNonLtdSelected.value
  return [
    {
      key: 'q1',
      topic: '公私资金隔离',
      title: nonLtd
        ? '经营账户向个人卡转钱，平时通常怎么记录用途？'
        : '公司公户往老板或个人卡转钱，平时通常怎么走账？',
      why: nonLtd
        ? '个体户/个独税后利润提款无 20% 分红个税，但需明确区分业主提款与个人消费，避免私费混入成本费用。'
        : '公转私长期挂“借款”跨年未还，税局可按 20% 税率视同分红追缴个税。',
      options: nonLtd
        ? [
            { val: 'A', label: '清晰区分经营支出与业主提款，个人消费不入经营账' },
            { val: 'B', label: '先备注“借款/备用金”转出，年底前会梳理平账' },
            { val: 'C', label: '经常混记往来或把个人/家庭开销挂在经营账里' },
          ]
        : [
            { val: 'A', label: '依法代扣个税走工资/分红，或极少公转私' },
            { val: 'B', label: '先备注“借款/备用金”转出，年底前会平掉账' },
            { val: 'C', label: '常备注“借款/往来款”转个人卡，跨年也没归还' },
          ],
    },
    {
      key: 'q2',
      topic: '个人垫资报销',
      title: '用自己微信/支付宝垫付公司花销后，账上怎么处理？',
      why: '私卡垫付不留痕，不仅利润虚高多交税，以后公户有钱也难合规转回个人。',
      options: [
        { val: 'A', label: '全公对公付款，或垫付后按单据及时报销入账' },
        { val: 'B', label: '平时直接付，年底再集中找票/凑数冲一笔' },
        { val: 'C', label: '经常私卡垫付，账上根本没记或长期挂在往来里' },
      ],
    },
    {
      key: 'q3',
      topic: '无票与成本票',
      title: '遇到没有发票的支出或个人外包，一般怎么入账？',
      why: nonLtd
        ? '找加油/餐饮等无关票顶账是金税四期高危红线，直接漏记又会多交经营所得个人所得税。'
        : '找加油/餐饮等无关票顶账是金税四期高危红线，直接漏记又会多交企业所得税。',
      options: [
        { val: 'A', label: '合规代开或按小额零星/代扣代缴规范处理' },
        { val: 'B', label: '挂在往来账里一直不平，或者干脆不算成本' },
        { val: 'C', label: '找其他加油票、餐饮票等无关发票顶替冲成本' },
      ],
    },
    {
      key: 'q4',
      topic: '账表与利润透明度',
      title: '现在能随时看清自己公司的账本和真实利润吗？',
      why: '长期做成“零利润/微亏”不仅触发税务预警，银行经营贷初筛也会直接拒贷。',
      options: [
        { val: 'A', label: '随时能看到真实盈亏，也能导出标准财务三表' },
        { val: 'B', label: '只收到过报税截图，从没见过自己的账本和利润表' },
        { val: 'C', label: '报表长期做成零利润或微亏，或者拿不出完整三表' },
      ],
    },
    {
      key: 'q5',
      topic: '开票与往来对账',
      title: '开出去的发票、客户回款和银行流水，平时对得上吗？',
      why: '银票不对账，容易出现没收到钱先交税、漏开发票滞纳金或坏账忘催。',
      options: [
        { val: 'A', label: '开票、收款与银行流水月月对平，往来清楚' },
        { val: 'B', label: '平时只看银行卡余额，开票回款全靠脑子记' },
        { val: 'C', label: '账面应收应付乱成一团，陈年往来一直对不上' },
      ],
    },
    {
      key: 'q6',
      topic: '研发与减税红利',
      title: '有软件开发、技术外包或算力等研发投入吗？',
      why: nonLtd
        ? '个体工商户/个人独资企业不适用企业所得税研发费用加计扣除，本题可直接选 C 或跳过。'
        : '有研发投入却没单独建辅助账，会白白错失 100% 研发费用加计扣除节税。',
      options: nonLtd
        ? [
            { val: 'A', label: '按普通项目成本归集，了解不适用加计扣除' },
            { val: 'B', label: '有研发投入（仅作内部项目成本参考）' },
            { val: 'C', label: '不适用 / 暂不涉及此项' },
          ]
        : [
            { val: 'A', label: '有研发投入，已按规范建立研发辅助账享受优惠' },
            { val: 'B', label: '有技术/研发支出，但全混在管理费用里没建辅助账' },
            { val: 'C', label: '目前没有研发投入，暂不涉及此项' },
          ],
    },
  ]
})

const answers = ref<Record<string, string>>({})
const currentStep = ref(0)
const activeQuestion = computed(() => quizQuestions.value[currentStep.value]!)
const answeredCount = computed(() => quizQuestions.value.filter(q => answers.value[q.key]).length)

function selectQuizOption(key: string, val: string) {
  answers.value = { ...answers.value, [key]: val }
  if (currentStep.value < quizQuestions.value.length - 1) {
    currentStep.value += 1
  }
}

// ── 余额表模式状态 ──
const uploadedFileName = ref('')
const parsedRows = ref<Record<string, unknown>[]>([])
const preview = ref<BalanceFilePreview | null>(null)
const selectedBalanceType = ref<'ending' | 'opening'>('ending')
const balanceAnswers = ref<Record<string, string>>({})

const followupHints = computed(() => detectBalanceFollowups(parsedRows.value))
const isBalanced = computed(() => {
  if (!preview.value) return true
  return Math.abs(Number(preview.value.debitTotal) - Number(preview.value.creditTotal)) < 0.01
})
const balanceDiffText = computed(() => {
  if (!preview.value) return '0.00'
  const diff = Math.abs(Number(preview.value.debitTotal) - Number(preview.value.creditTotal))
  return diff.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
})

const disclaimer = '本报告基于您提供的数据或回答按现行公开财税规则初筛，仅供经营自查与风险梳理参考，不构成法定审计、税务筹划担保或贷款授信结论；具体税前扣除、税务处理与申报结果，以主管税务机关口径及企业真实业务凭据为准。'

function fmtYuan(val: number): string {
  return `¥${val.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`
}

async function handleFileUpload(e: Event) {
  const target = e.target as HTMLInputElement
  const file = target.files?.[0]
  if (!file) return
  uploadedFileName.value = ''
  parsedRows.value = []
  preview.value = null
  balanceAnswers.value = {}
  loading.value = true
  try {
    const result = await parseBalanceFileWithPreview(file)
    parsedRows.value = result.rows
    preview.value = result.preview
    uploadedFileName.value = file.name
    selectedBalanceType.value = result.preview.balanceType === 'opening' ? 'opening' : 'ending'
    message.success(`已解析 ${result.rows.length} 条科目明细，可立即开始体检`)
  } catch (err: unknown) {
    message.error(err instanceof Error ? err.message : '文件解析失败，请检查是否为标准科目余额表')
  } finally {
    loading.value = false
    target.value = ''
  }
}

function canSubmit(): boolean {
  if (currentMode.value === 'quiz') {
    const meaningful = quizQuestions.value.filter(q => answers.value[q.key] && answers.value[q.key] !== 'UNKNOWN').length
    return meaningful >= 3
  }
  return parsedRows.value.length > 0
}

async function startScan() {
  if (currentMode.value === 'quiz' && !canSubmit()) {
    message.warning('请至少完成 3 道题目，以便为您生成准确的健康评分')
    return
  }
  if (currentMode.value === 'balance' && !parsedRows.value.length) {
    message.warning('请先上传科目余额表（支持 .xlsx / .xls / .csv）')
    return
  }

  loading.value = true
  reportError.value = ''
  try {
    const payload = currentMode.value === 'quiz'
      ? {
          mode: 'quiz' as const,
          answers: answers.value,
          profile: { companyType: companyType.value, vatType: vatType.value },
          useAi: useAi.value,
        }
      : {
          mode: 'balance' as const,
          rows: parsedRows.value,
          answers: balanceAnswers.value,
          profile: { companyType: companyType.value, vatType: vatType.value },
          balanceMeta: {
            balanceType: preview.value?.balanceType === 'opening' ? 'opening' : selectedBalanceType.value,
            currencyUnit: preview.value?.unit || 'yuan',
            confirmed: true,
            complete: true,
          },
          useAi: useAi.value,
        }
    report.value = await submitHealthScan(payload)
    reportSerial.value = `SCAN-${Date.now().toString().slice(-6)}`
    message.success('体检报告已生成')
  } catch (err: unknown) {
    const msg = (err && typeof err === 'object' && 'response' in err)
      ? String((err as { response?: { data?: { detail?: unknown } } }).response?.data?.detail || '')
      : ''
    reportError.value = msg || (err instanceof Error ? err.message : '体检分析失败，请稍后重试')
    message.error(reportError.value)
  } finally {
    loading.value = false
  }
}

function severityLabel(sev: string): string {
  return ({ CRITICAL: '高危红线', HIGH: '重点隐患', MEDIUM: '需关注', LOW: '轻度提醒' } as Record<string, string>)[sev] || '提醒'
}

function checkStatusLabel(status: string): string {
  return ({ PASS: '已检查', RISK: '有隐患', UNKNOWN: '待补充', NA: '不涉及', ERROR: '异常' } as Record<string, string>)[status] || status
}

const analysisSourceLabel = computed(() => {
  const src = report.value?.meta?.analysisSource
  if (src === 'llm') return '规则引擎 + AI 解读'
  return '规则引擎核验'
})

const hasHighFlag = computed(() =>
  Boolean(report.value?.flags?.some(f => f.severity === 'CRITICAL' || f.severity === 'HIGH')),
)

const displayLevelLabel = computed(() => {
  if (!report.value) return ''
  if (report.value.totalScore != null && report.value.totalScore >= 85 && hasHighFlag.value) {
    return '总体可控 · 含重点隐患'
  }
  return report.value.levelLabel
})

const verdictTone = computed<'danger' | 'warning' | 'healthy' | 'neutral'>(() => {
  if (!report.value || report.value.totalScore == null) return 'neutral'
  if (report.value.healthLevel === 'HIGH_RISK') return 'danger'
  if (report.value.healthLevel === 'MEDIUM_RISK' || hasHighFlag.value) return 'warning'
  if (report.value.healthLevel === 'HEALTHY') return 'healthy'
  return 'neutral'
})

const highRiskCount = computed(() =>
  (report.value?.flags || []).filter(f => f.severity === 'CRITICAL' || f.severity === 'HIGH').length,
)

const scorePercent = computed(() =>
  Math.max(0, Math.min(100, Number(report.value?.totalScore ?? 0))),
)

const generatedDate = computed(() => {
  const d = new Date()
  const m = String(d.getMonth() + 1).padStart(2, '0')
  const day = String(d.getDate()).padStart(2, '0')
  return `${d.getFullYear()}-${m}-${day}`
})

function reportSummary(): string {
  if (!report.value) return ''
  const scoreText = report.value.totalScore == null ? '暂未评分' : `${report.value.totalScore} 分（${displayLevelLabel.value}）`
  const flagLines = (report.value.flags || []).map((f, i) => `${i + 1}. [${severityLabel(f.severity)}] ${f.painTitle || f.name}：${f.desc} 建议：${f.fix}`)
  return [
    `梭罗记账 · 企业财税健康初筛底稿（${reportSerial.value}）`,
    `综合评级：${scoreText}`,
    `总诊断：${report.value.oneSentenceVerdict}`,
    `税局视角：${report.value.taxBureauView?.details || ''}`,
    `银行视角：${report.value.bankFunderView?.details || ''}`,
    ...(flagLines.length ? ['重点核查与整改事项：', ...flagLines] : ['未检出高频红线隐患']),
    `核验口径：${analysisSourceLabel.value}`,
    disclaimer,
  ].join('\n')
}

async function copyReportSummary() {
  try {
    if (!navigator.clipboard?.writeText) throw new Error('clipboard unavailable')
    await navigator.clipboard.writeText(reportSummary())
    message.success('体检摘要已复制')
  } catch {
    message.error('复制失败，请手动复制报告内容')
  }
}

async function saveReportImage() {
  if (!workpaperEl.value || savingImage.value) return
  savingImage.value = true
  try {
    await saveWorkpaperImage(workpaperEl.value, reportSerial.value || 'solobooks-scan')
    message.success('体检长图已保存')
  } catch {
    message.error('图片生成失败，请重试')
  } finally {
    savingImage.value = false
  }
}

function switchToBalanceCheck() {
  report.value = null
  currentMode.value = 'balance'
}

function restartScan() {
  report.value = null
  reportError.value = ''
}

function goAction(route?: string) {
  router.push(route || '/login')
}
</script>

<template>
  <div class="audit-scan-page">
    <header class="scan-header">
      <div class="header-inner">
        <button class="brand-wrap" @click="router.push('/')">
          <img src="/solo-logo.png" alt="SoloBooks" class="brand-logo" />
          <span>梭罗记账 · 3分钟财务健康体检</span>
        </button>
        <div class="header-actions">
          <NButton quaternary size="small" @click="router.push('/')">返回官网</NButton>
          <NButton type="primary" size="small" @click="router.push('/login')">免费平行试记</NButton>
        </div>
      </div>
    </header>

    <main class="scan-main">
      <!-- 顶部 Hero -->
      <section v-if="!report" class="scan-hero">
        <p class="eyebrow">免登录 · 免存即焚 · 3 分钟自查</p>
        <h1>别等税局预警、银行拒贷，才发现账本早就埋了雷</h1>
        <p class="hero-sub">无需会计基础。做 6 道经营常识题（90 秒），或导入一张科目余额表（2 分钟），系统按财税合规规则初筛公私混同、20% 借款个税、找票顶账与增值税口径异常。</p>

        <div class="mode-tabs" role="tablist" aria-label="体检方式">
          <button
            class="mode-tab-btn"
            :class="{ active: currentMode === 'quiz' }"
            @click="currentMode = 'quiz'"
          >
            <i class="ri-flashlight-line" />
            90 秒经营快检
          </button>
          <button
            class="mode-tab-btn"
            :class="{ active: currentMode === 'balance' }"
            @click="currentMode = 'balance'"
          >
            <i class="ri-file-excel-2-line" />
            上传科目余额表深扫
          </button>
        </div>
      </section>

      <!-- 输入区 -->
      <section v-if="!report" class="scan-card">
        <!-- 1. 极简主体与纳税人配置条 -->
        <div class="context-panel">
          <div class="company-strip">
            <span class="strip-label">企业形态（选填）</span>
            <div class="pill-group">
              <button
                v-for="item in companyTypes"
                :key="item.val"
                type="button"
                class="pill-btn"
                :class="{ active: companyType === item.val }"
                @click="companyType = item.val"
              >
                {{ item.label }}
              </button>
            </div>
            <span v-if="isNonLtdSelected" class="strip-beta-note">
              仅适用查账征收（核定征收/定期定额暂不适用）
            </span>
          </div>

          <div v-if="currentMode === 'balance'" class="company-strip strip-secondary">
            <span class="strip-label">纳税人身份（选填）</span>
            <div class="pill-group">
              <button
                v-for="item in vatTypes"
                :key="item.val"
                type="button"
                class="pill-btn"
                :class="{ active: vatType === item.val }"
                @click="vatType = item.val"
              >
                {{ item.label }}
              </button>
            </div>
          </div>
        </div>

        <!-- 2A. 90秒经营快检（分步单卡） -->
        <div v-if="currentMode === 'quiz'" class="quiz-wizard">
          <div class="wizard-progress">
            <div class="progress-text">
              <span>第 {{ currentStep + 1 }} / {{ quizQuestions.length }} 题 · {{ activeQuestion.topic }}</span>
              <span>已完成 {{ answeredCount }} / {{ quizQuestions.length }}</span>
            </div>
            <div class="progress-track">
              <div
                class="progress-fill"
                :style="{ width: `${((currentStep + 1) / quizQuestions.length) * 100}%` }"
              />
            </div>
            <div class="step-dots">
              <button
                v-for="(q, idx) in quizQuestions"
                :key="q.key"
                class="step-dot"
                :class="{ current: idx === currentStep, done: !!answers[q.key] }"
                :aria-label="`第 ${idx + 1} 题`"
                @click="currentStep = idx"
              >
                {{ idx + 1 }}
              </button>
            </div>
          </div>

          <div class="question-stage">
            <h2>{{ activeQuestion.title }}</h2>
            <p class="question-why"><i class="ri-information-line" /> {{ activeQuestion.why }}</p>

            <div class="option-cards">
              <button
                v-for="opt in activeQuestion.options"
                :key="opt.val"
                class="option-card"
                :class="{ selected: answers[activeQuestion.key] === opt.val }"
                @click="selectQuizOption(activeQuestion.key, opt.val)"
              >
                <span class="opt-badge">{{ opt.val }}</span>
                <span class="opt-text">{{ opt.label }}</span>
                <i v-if="answers[activeQuestion.key] === opt.val" class="ri-checkbox-circle-fill opt-check" />
              </button>
            </div>

            <div class="wizard-nav">
              <button
                class="nav-link"
                :disabled="currentStep === 0"
                @click="currentStep = Math.max(0, currentStep - 1)"
              >
                ← 上一题
              </button>
              <button
                class="nav-skip"
                @click="selectQuizOption(activeQuestion.key, 'UNKNOWN')"
              >
                不清楚，跳过这题
              </button>
              <button
                v-if="currentStep < quizQuestions.length - 1"
                class="nav-link"
                @click="currentStep += 1"
              >
                下一题 →
              </button>
            </div>
          </div>
        </div>

        <!-- 2B. 2分钟传表深扫 -->
        <div v-else class="balance-wizard">
          <label class="upload-dropzone">
            <input type="file" accept=".xlsx,.xls,.csv" @change="handleFileUpload" />
            <div class="upload-icon-badge">
              <i class="ri-upload-cloud-2-line upload-icon" />
            </div>
            <strong>{{ uploadedFileName || '点击选择科目余额表（.xlsx / .xls / .csv）' }}</strong>
            <span>建议导出包含「期初 / 本年累计发生额 / 期末余额」的完整标准表，支持一键识别风险探针</span>
            <div class="privacy-pledges">
              <span><i class="ri-shield-check-line" /> 浏览器本地解析</span>
              <span><i class="ri-eye-off-line" /> 自动脱敏客商与人名</span>
              <span><i class="ri-delete-bin-line" /> 免存即焚不落库</span>
            </div>
          </label>

          <div v-if="preview" class="balance-summary-card">
            <div class="summary-stats">
              <div class="stat-item">
                <span>已识别科目</span>
                <strong>{{ parsedRows.length }} 项</strong>
              </div>
              <div class="stat-item">
                <span>试算平衡</span>
                <strong :class="isBalanced ? 'text-income' : 'text-expense'">
                  {{ isBalanced ? '借贷平衡' : `差额 ¥${balanceDiffText}` }}
                </strong>
              </div>
              <div class="stat-item">
                <span>表内异常线索</span>
                <strong :class="(followupHints.hasLoanClue || followupHints.hasAdvanceClue) ? 'text-warning' : 'text-income'">
                  {{ followupHints.hasLoanClue ? `其他应收 ${fmtYuan(followupHints.loanAmount)}` : followupHints.hasAdvanceClue ? `预收款 ${fmtYuan(followupHints.advanceAmount)}` : '初筛未见大额挂账' }}
                </strong>
              </div>
            </div>

            <div v-if="preview.balanceType === 'unknown'" class="inline-balance-type">
              <span>未自动识别期别，这张表是：</span>
              <button
                class="pill-btn"
                :class="{ active: selectedBalanceType === 'ending' }"
                @click="selectedBalanceType = 'ending'"
              >
                期末余额（推荐）
              </button>
              <button
                class="pill-btn"
                :class="{ active: selectedBalanceType === 'opening' }"
                @click="selectedBalanceType = 'opening'"
              >
                期初余额
              </button>
            </div>
            <p v-else-if="preview.balanceType === 'opening'" class="opening-tip">
              <i class="ri-error-warning-line" /> 检测到当前为期初余额表，报告将基于期初数据进行线索提示。
            </p>

            <!-- 仅按表内真实线索弹出 0~2 个追问 -->
            <div v-if="followupHints.hasLoanClue" class="smart-followup">
              <p class="followup-title">补充确认 1：表内「其他应收款 / 备用金」有 {{ fmtYuan(followupHints.loanAmount) }}，主要是？</p>
              <div class="pill-group">
                <button
                  v-for="opt in [
                    { val: 'SHAREHOLDER', label: '股东/老板个人借用' },
                    { val: 'EMPLOYEE', label: '员工业务备用金' },
                    { val: 'UNKNOWN', label: '不清楚' },
                  ]"
                  :key="opt.val"
                  class="pill-btn"
                  :class="{ active: balanceAnswers.loanCounterparty === opt.val }"
                  @click="balanceAnswers = { ...balanceAnswers, loanCounterparty: opt.val }"
                >
                  {{ opt.label }}
                </button>
              </div>
            </div>

            <div v-if="followupHints.hasAdvanceClue" class="smart-followup">
              <p class="followup-title">补充确认：表内「预收账款 / 合同负债」有 {{ fmtYuan(followupHints.advanceAmount) }}，对应服务或货物交付了吗？</p>
              <div class="pill-group">
                <button
                  v-for="opt in [
                    { val: 'YES', label: '已交付或部分交付' },
                    { val: 'NO', label: '尚未交付' },
                    { val: 'UNKNOWN', label: '不清楚' },
                  ]"
                  :key="opt.val"
                  class="pill-btn"
                  :class="{ active: balanceAnswers.advancePerformance === opt.val }"
                  @click="balanceAnswers = { ...balanceAnswers, advancePerformance: opt.val }"
                >
                  {{ opt.label }}
                </button>
              </div>
            </div>
          </div>
        </div>

        <!-- 底部提交区 -->
        <div class="submit-footer">
          <label class="ai-toggle">
            <input v-model="useAi" type="checkbox" />
            <span>开启 AI 财务官大白话解读（仅向模型发送脱敏后的风险规则代号）</span>
          </label>
          <p v-if="reportError" class="error-banner" role="alert">{{ reportError }}</p>
          <button
            class="scan-cta-btn"
            :disabled="loading || !canSubmit()"
            @click="startScan"
          >
            {{ loading ? '正在扫描分析中…' : '立即生成我的体检报告' }}
          </button>
        </div>
      </section>

      <!-- 报告区：事务所级财税诊断底稿 -->
      <section v-else class="report-section">
        <div class="report-topbar">
          <div class="report-topbar-left">
            <span class="doc-eyebrow">免登录 · 免存即焚 · 初筛简报</span>
            <h1>企业财税健康初筛底稿</h1>
          </div>
          <div class="report-actions">
            <button @click="copyReportSummary"><i class="ri-file-copy-line" /> 复制摘要</button>
            <button :disabled="savingImage" @click="saveReportImage">
              <i class="ri-image-line" /> {{ savingImage ? '正在生成长图…' : '保存长图' }}
            </button>
            <button v-if="currentMode === 'quiz'" @click="switchToBalanceCheck">
              <i class="ri-file-excel-2-line" /> 再传余额表复核
            </button>
            <button @click="restartScan"><i class="ri-refresh-line" /> 重新体检</button>
          </div>
        </div>

        <article ref="workpaperEl" class="audit-workpaper">
          <!-- 底稿眉栏 -->
          <div class="workpaper-masthead">
            <div class="masthead-brand">
              <span class="masthead-doc-name">SOLOBOOKS · 财税风险初筛工作底稿</span>
              <span class="masthead-mode">
                {{ currentMode === 'balance' ? '科目余额表深度扫描' : '经营规范快速自查' }}
              </span>
            </div>
            <div class="masthead-meta">
              <span>编号 <strong>{{ reportSerial }}</strong></span>
              <span class="meta-sep">·</span>
              <span>日期 {{ generatedDate }}</span>
              <span class="meta-sep">·</span>
              <span>{{ analysisSourceLabel }}</span>
            </div>
          </div>

          <!-- 执行摘要：非对称双栏（评分卡尺 + 总诊断） -->
          <div class="verdict-hero" :class="`tone-${verdictTone}`">
            <div class="score-gauge">
              <div class="score-readout">
                <span class="score-num">{{ report.totalScore ?? '—' }}</span>
                <span class="score-unit">{{ report.totalScore != null ? '/ 100' : '信息不足' }}</span>
              </div>
              <span class="level-pill" :class="`pill-${verdictTone}`">
                <span class="status-dot" />
                {{ displayLevelLabel }}
              </span>
              <div v-if="report.totalScore != null" class="score-scale" aria-hidden="true">
                <div class="scale-track">
                  <div class="scale-fill" :class="`fill-${verdictTone}`" :style="{ width: `${scorePercent}%` }" />
                </div>
                <div class="scale-ticks">
                  <span>0</span>
                  <span>65</span>
                  <span>85</span>
                  <span>100</span>
                </div>
              </div>
              <div class="gauge-metrics">
                <div class="gm-item">
                  <span>检出隐患</span>
                  <strong>{{ report.flags?.length ?? 0 }}</strong>
                </div>
                <div class="gm-item">
                  <span>重点项</span>
                  <strong :class="{ 'text-warn': highRiskCount > 0 }">{{ highRiskCount }}</strong>
                </div>
                <div class="gm-item">
                  <span>规则覆盖</span>
                  <strong>{{ report.coverage?.percent ?? 0 }}%</strong>
                </div>
              </div>
            </div>

            <div class="verdict-content">
              <span class="section-kicker">综合诊断结论</span>
              <p class="verdict-headline">{{ report.oneSentenceVerdict }}</p>
              <div class="urgent-strip">
                <span class="urgent-tag">优先整改建议</span>
                <p>{{ report.urgentAction }}</p>
              </div>
            </div>
          </div>

          <!-- 外部审查双视角：一体化双栏对照 -->
          <div class="perspectives-grid">
            <div class="perspective-card tax-card">
              <div class="p-head">
                <span class="p-title"><i class="ri-shield-check-line" /> 税局稽查视角</span>
                <span class="p-badge" :class="`risk-${report.taxBureauView?.riskLevel || 'unknown'}`">
                  <span class="status-dot" />
                  {{ report.taxBureauView?.riskLevel === 'high' ? '重点预警' : report.taxBureauView?.riskLevel === 'medium' ? '需核查' : report.taxBureauView?.riskLevel === 'low' ? '风险较低' : '待评估' }}
                </span>
              </div>
              <p>{{ report.taxBureauView?.details }}</p>
              <div v-if="report.taxBureauView?.checkChain" class="p-chain">
                涉及规则：{{ report.taxBureauView.checkChain }}
              </div>
            </div>
            <div class="perspective-card bank-card">
              <div class="p-head">
                <span class="p-title"><i class="ri-bank-line" /> 银行 / 资方授信视角</span>
                <span class="p-badge" :class="`credit-${report.bankFunderView?.creditLevel || 'unknown'}`">
                  <span class="status-dot" />
                  {{ report.bankFunderView?.creditLevel === 'high' ? '信用良好' : report.bankFunderView?.creditLevel === 'medium' ? '存在扣分' : report.bankFunderView?.creditLevel === 'low' ? '易被拒贷' : '待评估' }}
                </span>
              </div>
              <p>{{ report.bankFunderView?.details }}</p>
              <div v-if="report.bankFunderView?.checkChain" class="p-chain">
                涉及规则：{{ report.bankFunderView.checkChain }}
              </div>
            </div>
          </div>

          <!-- 四维健康刻度条 -->
          <div v-if="report.dimensions?.length" class="dimensions-strip">
            <div v-for="dim in report.dimensions" :key="dim.key" class="dim-tile">
              <div class="dim-tile-head">
                <span class="dim-name">{{ dim.name }}</span>
                <strong class="dim-score" :class="`dim-${dim.status}`">
                  {{ dim.score != null ? `${dim.score} 分` : dim.statusLabel }}
                </strong>
              </div>
              <div class="dim-bar-track">
                <div
                  class="dim-bar-fill"
                  :class="`bar-${dim.status}`"
                  :style="{ width: dim.score != null ? `${dim.score}%` : '0%' }"
                />
              </div>
              <p>{{ dim.detail }}</p>
            </div>
          </div>

          <!-- 重点核查与整改事项 -->
          <div class="flags-section">
            <div class="section-header-row">
              <h3>{{ report.flags?.length ? `重点核查与整改事项（${report.flags.length}）` : '风险初筛结论' }}</h3>
              <span v-if="report.flags?.length" class="section-sub-note">按涉税敏感度与影响分值排序</span>
            </div>
            <div v-if="report.flags?.length" class="flags-list">
              <div v-for="(flag, idx) in report.flags" :key="flag.code" class="flag-card">
                <div class="flag-head">
                  <span class="finding-index">{{ String(idx + 1).padStart(2, '0') }}</span>
                  <span class="sev-badge" :class="`sev-${flag.severity}`">{{ severityLabel(flag.severity) }}</span>
                  <h4>{{ flag.painTitle || flag.name }}</h4>
                  <span v-if="flag.amount" class="flag-amount">涉及金额 {{ flag.amount }}</span>
                </div>
                <p v-if="flag.estimatedExposure" class="exposure-callout">
                  <i class="ri-alert-line" /> {{ flag.estimatedExposure }}
                </p>
                <div class="flag-body-grid">
                  <div class="flag-kv">
                    <span class="kv-label">风险说明</span>
                    <p class="flag-desc">{{ flag.desc }}</p>
                  </div>
                  <div class="flag-kv">
                    <span class="kv-label">整改建议</span>
                    <p class="flag-fix">{{ flag.fix }}</p>
                  </div>
                </div>
                <div class="flag-foot">
                  <span v-if="flag.legalBasis" class="legal-basis">依据：{{ flag.legalBasis }}</span>
                  <button class="flag-cta" @click="goAction(flag.ctaRoute)">{{ flag.ctaLabel || '查看处理方案' }} →</button>
                </div>
              </div>
            </div>
            <div v-else class="clean-pass-card">
              <i class="ri-shield-check-fill" />
              <div>
                <strong>未触发高频财税红线</strong>
                <p>当前作答或表内科目未见明显公私混同、找票顶账或试算失衡隐患。建议持续按月核对票流账保持留痕。</p>
              </div>
            </div>
          </div>

          <!-- 可折叠的专业规则核查工作表 -->
          <details class="tech-details">
            <summary>
              <span>查看专业规则核查明细</span>
              <span class="summary-meta">共 {{ report.checks?.length ?? 0 }} 项 · 覆盖率 {{ report.coverage?.percent ?? 0 }}%</span>
            </summary>
            <div class="checks-table-wrap">
              <table class="checks-table">
                <thead>
                  <tr>
                    <th>编号</th>
                    <th>核查事项</th>
                    <th>结论</th>
                    <th>核查记录</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="check in report.checks" :key="check.code">
                    <td class="check-code">{{ check.code }}</td>
                    <td class="check-name">{{ check.name }}</td>
                    <td>
                      <span class="check-status" :class="`st-${check.status}`">
                        <span class="status-dot" />
                        {{ checkStatusLabel(check.status) }}
                      </span>
                    </td>
                    <td class="check-obs">{{ check.observed }}</td>
                  </tr>
                </tbody>
              </table>
            </div>
          </details>

          <!-- 底部单一主行动引导条 -->
          <div class="workpaper-cta-band">
            <div class="cta-band-copy">
              <strong>已有代账也无需立即切换</strong>
              <p>可导入同份科目余额表，在梭罗记账开启平行试记 1 个月逐项比对风险与税务口径；报税仍可由原代账完成。</p>
            </div>
            <button class="primary-convert-btn" @click="goAction(report.flags?.[0]?.ctaRoute || '/login')">
              {{ report.flags?.[0]?.ctaLabel || '免费开启平行试记' }} →
            </button>
          </div>

          <p class="disclaimer">{{ disclaimer }}</p>
        </article>
      </section>
    </main>
  </div>
</template>

<style scoped>
.audit-scan-page {
  min-height: 100vh;
  background: var(--solo-bg-page);
  color: var(--solo-text-primary);
  font-family: Inter, 'PingFang SC', 'Noto Sans SC', system-ui, sans-serif;
}

.scan-header {
  background: var(--solo-bg-card);
  border-bottom: 1px solid var(--solo-border-light);
}

.header-inner {
  max-width: 960px;
  margin: auto;
  padding: 14px 24px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.brand-wrap {
  display: flex;
  align-items: center;
  gap: 10px;
  font-weight: 650;
  font-size: 15px;
  border: 0;
  background: transparent;
  color: var(--solo-text-primary);
  cursor: pointer;
}

.brand-logo {
  width: 28px;
  height: 28px;
  object-fit: contain;
}

.header-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}

.scan-main {
  max-width: 960px;
  margin: auto;
  padding: 32px 24px 72px;
}

/* Hero */
.scan-hero {
  margin-bottom: 24px;
}

.eyebrow {
  color: var(--solo-primary);
  font-size: 12px;
  font-weight: 600;
  letter-spacing: 0.04em;
  margin: 0 0 8px;
}

.scan-hero h1 {
  font-size: clamp(24px, 3.2vw, 32px);
  font-weight: 700;
  line-height: 1.25;
  letter-spacing: -0.02em;
  text-wrap: balance;
  margin: 0 0 10px;
  color: var(--solo-text-primary);
}

.hero-sub {
  max-width: 68ch;
  color: var(--solo-text-secondary);
  font-size: 14px;
  line-height: 1.65;
  margin: 0;
}

.mode-tabs {
  display: inline-flex;
  gap: 4px;
  padding: 4px;
  margin-top: 20px;
  background: var(--solo-bg-soft);
  border: 1px solid var(--solo-border-light);
  border-radius: var(--solo-radius-pill);
}

.mode-tab-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  background: transparent;
  border: 0;
  border-radius: var(--solo-radius-pill);
  padding: 8px 18px;
  cursor: pointer;
  color: var(--solo-text-secondary);
  font-size: 13.5px;
  font-weight: 600;
  transition: background-color 0.16s ease, color 0.16s ease, box-shadow 0.16s ease;
}

.mode-tab-btn:hover {
  color: var(--solo-text-primary);
}

.mode-tab-btn.active {
  background: var(--solo-bg-card);
  color: var(--solo-primary);
  box-shadow: var(--solo-shadow-sm);
}

/* 主面板 */
.scan-card,
.audit-workpaper {
  background: var(--solo-bg-card);
  border: 1px solid var(--solo-border);
  border-radius: var(--solo-radius-lg);
  padding: 28px;
  box-shadow: var(--solo-shadow-sm);
}

.context-panel {
  background: var(--solo-bg-soft);
  border: 1px solid var(--solo-border-light);
  border-radius: var(--solo-radius);
  padding: 14px 16px;
  margin-bottom: 24px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.company-strip {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px 10px;
}

.strip-secondary {
  padding-top: 10px;
  border-top: 1px solid var(--solo-border-light);
}

.strip-label {
  font-size: 12.5px;
  color: var(--solo-text-secondary);
  font-weight: 600;
  min-width: 118px;
}

.pill-group {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.pill-btn {
  border: 1px solid var(--solo-border);
  background: var(--solo-bg-card);
  color: var(--solo-text-secondary);
  border-radius: var(--solo-radius-pill);
  padding: 5px 13px;
  font-size: 12.5px;
  font-weight: 500;
  cursor: pointer;
  transition: border-color 0.15s ease, background-color 0.15s ease, color 0.15s ease;
}

.pill-btn:hover:not(:disabled) {
  border-color: var(--solo-primary);
  color: var(--solo-primary);
}

.pill-btn.active {
  background: var(--solo-primary);
  border-color: var(--solo-primary);
  color: var(--solo-bg-card);
  font-weight: 600;
}

.pill-btn:disabled {
  opacity: 0.55;
  cursor: not-allowed;
  background: var(--solo-bg-soft);
  color: var(--solo-text-muted);
}

.strip-beta-note {
  font-size: 12px;
  color: var(--solo-text-muted);
}

/* 问卷分步向导 */
.wizard-progress {
  margin-bottom: 20px;
}

.progress-text {
  display: flex;
  justify-content: space-between;
  font-size: 13px;
  color: var(--solo-text-secondary);
  font-weight: 600;
  font-variant-numeric: tabular-nums;
  margin-bottom: 8px;
}

.progress-track {
  height: 4px;
  background: var(--solo-border-light);
  border-radius: var(--solo-radius-pill);
  overflow: hidden;
}

.progress-fill {
  height: 100%;
  background: var(--solo-primary);
  transition: width 0.2s ease;
}

.step-dots {
  display: flex;
  gap: 8px;
  margin-top: 12px;
}

.step-dot {
  width: 28px;
  height: 28px;
  border-radius: var(--solo-radius-pill);
  border: 1px solid var(--solo-border);
  background: var(--solo-bg-card);
  color: var(--solo-text-muted);
  font-size: 12px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
  cursor: pointer;
  transition: all 0.15s ease;
}

.step-dot.done {
  background: var(--solo-bg-blue-soft);
  border-color: var(--solo-primary);
  color: var(--solo-primary);
}

.step-dot.current {
  background: var(--solo-primary);
  border-color: var(--solo-primary);
  color: var(--solo-bg-card);
}

.question-stage h2 {
  font-size: 19px;
  font-weight: 650;
  margin: 0 0 10px;
  color: var(--solo-text-primary);
  line-height: 1.4;
}

.question-why {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  font-size: 13px;
  color: var(--solo-text-secondary);
  background: var(--solo-bg-soft);
  padding: 10px 12px;
  border-radius: var(--solo-radius);
  margin: 0 0 18px;
  line-height: 1.55;
}

.question-why i {
  color: var(--solo-primary);
  margin-top: 2px;
  flex-shrink: 0;
}

.option-cards {
  display: grid;
  gap: 10px;
}

.option-card {
  display: flex;
  align-items: center;
  gap: 12px;
  text-align: left;
  padding: 14px 16px;
  border: 1px solid var(--solo-border);
  border-radius: var(--solo-radius);
  background: var(--solo-bg-card);
  cursor: pointer;
  transition: border-color 0.15s ease, background-color 0.15s ease;
  color: var(--solo-text-primary);
}

.option-card:hover {
  border-color: var(--solo-primary);
  background: var(--solo-bg-soft);
}

.option-card.selected {
  border-color: var(--solo-primary);
  background: var(--solo-bg-blue-soft);
}

.opt-badge {
  width: 26px;
  height: 26px;
  border-radius: var(--solo-radius-sm);
  background: var(--solo-bg-soft);
  color: var(--solo-text-secondary);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-weight: 700;
  font-size: 12.5px;
  flex-shrink: 0;
}

.option-card.selected .opt-badge {
  background: var(--solo-primary);
  color: var(--solo-bg-card);
}

.opt-text {
  flex: 1;
  font-size: 14.5px;
  line-height: 1.45;
  font-weight: 500;
}

.opt-check {
  color: var(--solo-primary);
  font-size: 18px;
}

.wizard-nav {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-top: 18px;
  padding-top: 12px;
  border-top: 1px solid var(--solo-border-light);
}

.nav-link,
.nav-skip {
  background: transparent;
  border: 0;
  color: var(--solo-text-secondary);
  font-size: 13px;
  cursor: pointer;
  padding: 6px 4px;
}

.nav-link:disabled {
  opacity: 0.4;
  cursor: not-allowed;
}

.nav-skip {
  color: var(--solo-text-muted);
  text-decoration: underline;
}

/* 余额表上传区 */
.upload-dropzone {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 8px;
  border: 1.5px dashed var(--solo-border);
  border-radius: var(--solo-radius-lg);
  padding: 32px 20px;
  background: var(--solo-bg-page);
  cursor: pointer;
  text-align: center;
  transition: border-color 0.15s ease, background-color 0.15s ease;
}

.upload-dropzone:hover {
  border-color: var(--solo-primary);
  background: var(--solo-bg-blue-soft);
}

.upload-dropzone input {
  display: none;
}

.upload-icon-badge {
  width: 44px;
  height: 44px;
  border-radius: var(--solo-radius);
  background: var(--solo-bg-blue-soft);
  color: var(--solo-primary);
  display: inline-flex;
  align-items: center;
  justify-content: center;
}

.upload-icon {
  font-size: 22px;
}

.upload-dropzone strong {
  font-size: 15px;
  font-weight: 650;
  color: var(--solo-text-primary);
}

.upload-dropzone span {
  font-size: 13px;
  color: var(--solo-text-secondary);
  max-width: 56ch;
  line-height: 1.5;
}

.privacy-pledges {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 12px 18px;
  margin-top: 6px;
}

.privacy-pledges span {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 12px;
  color: var(--solo-text-muted);
}

.privacy-pledges i {
  color: var(--solo-primary);
}

.balance-summary-card {
  margin-top: 18px;
  padding: 16px;
  border-radius: var(--solo-radius);
  background: var(--solo-bg-soft);
  border: 1px solid var(--solo-border-light);
}

.summary-stats {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 12px;
}

.stat-item {
  background: var(--solo-bg-card);
  border: 1px solid var(--solo-border);
  border-radius: var(--solo-radius);
  padding: 12px;
  display: grid;
  gap: 4px;
}

.stat-item span {
  font-size: 12px;
  color: var(--solo-text-muted);
}

.stat-item strong {
  font-size: 16px;
  font-variant-numeric: tabular-nums;
  color: var(--solo-text-primary);
}

.text-income {
  color: var(--solo-income) !important;
}

.text-expense {
  color: var(--solo-expense) !important;
}

.text-warning {
  color: var(--solo-warning) !important;
}

.inline-balance-type {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin-top: 14px;
  font-size: 13px;
  color: var(--solo-text-secondary);
}

.opening-tip {
  margin: 12px 0 0;
  font-size: 13px;
  color: var(--solo-warning);
  display: flex;
  align-items: center;
  gap: 6px;
}

.smart-followup {
  margin-top: 16px;
  padding-top: 14px;
  border-top: 1px solid var(--solo-border);
}

.followup-title {
  font-size: 13.5px;
  font-weight: 600;
  color: var(--solo-text-primary);
  margin: 0 0 10px;
}

.submit-footer {
  margin-top: 24px;
  padding-top: 20px;
  border-top: 1px solid var(--solo-border-light);
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.ai-toggle {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  color: var(--solo-text-secondary);
  cursor: pointer;
}

.error-banner {
  color: var(--solo-expense);
  background: var(--solo-expense-bg);
  padding: 10px 12px;
  border-radius: var(--solo-radius);
  font-size: 13px;
  margin: 0;
}

.scan-cta-btn {
  border: 0;
  background: var(--solo-primary);
  color: var(--solo-bg-card);
  padding: 13px 24px;
  border-radius: var(--solo-radius-control);
  font-size: 15px;
  font-weight: 650;
  cursor: pointer;
  transition: background-color 0.16s ease, transform 0.1s ease;
}

.scan-cta-btn:hover:not(:disabled) {
  background: var(--solo-primary-light);
}

.scan-cta-btn:active:not(:disabled) {
  background: var(--solo-primary-dark);
  transform: translateY(1px);
}

.scan-cta-btn:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

/* 报告视图：事务所底稿风格 */
.report-topbar {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
  margin-bottom: 16px;
}

.report-topbar-left .doc-eyebrow {
  display: block;
  font-size: 12px;
  font-weight: 600;
  color: var(--solo-primary);
  margin-bottom: 4px;
}

.report-topbar-left h1 {
  margin: 0;
  font-size: 24px;
  font-weight: 650;
  letter-spacing: -0.02em;
  color: var(--solo-text-primary);
}

.report-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  flex-wrap: wrap;
}

.report-actions button {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  background: var(--solo-bg-card);
  border: 1px solid var(--solo-border);
  border-radius: var(--solo-radius-control);
  padding: 8px 14px;
  font-size: 13px;
  font-weight: 500;
  color: var(--solo-text-primary);
  cursor: pointer;
  transition: border-color 0.15s ease, background-color 0.15s ease;
}

.report-actions button:hover:not(:disabled) {
  border-color: var(--solo-primary);
  color: var(--solo-primary);
}

.workpaper-masthead {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px 16px;
  padding-bottom: 14px;
  margin-bottom: 20px;
  border-bottom: 1px solid var(--solo-border);
}

.masthead-brand {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.masthead-doc-name {
  font-family: var(--solo-font-mono);
  font-size: 11.5px;
  font-weight: 600;
  letter-spacing: 0.04em;
  color: var(--solo-text-primary);
}

.masthead-mode {
  font-size: 12px;
  font-weight: 500;
  padding: 2px 8px;
  border-radius: var(--solo-radius-sm);
  background: var(--solo-bg-soft);
  color: var(--solo-text-secondary);
}

.masthead-meta {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--solo-text-muted);
  font-variant-numeric: tabular-nums;
}

.masthead-meta strong {
  color: var(--solo-text-primary);
  font-family: var(--solo-font-mono);
}

.meta-sep {
  color: var(--solo-border);
}

/* 执行摘要：静纸白卡 + 细顶线 + 刻度标尺 */
.verdict-hero {
  display: grid;
  grid-template-columns: 236px minmax(0, 1fr);
  gap: 24px;
  padding: 22px;
  border-radius: var(--solo-radius);
  background: var(--solo-bg-card);
  border: 1px solid var(--solo-border);
  border-top: 3px solid var(--solo-border);
}

.verdict-hero.tone-danger {
  border-top-color: var(--solo-expense);
}

.verdict-hero.tone-warning {
  border-top-color: var(--solo-warning);
}

.verdict-hero.tone-healthy {
  border-top-color: var(--solo-income);
}

.score-gauge {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding-right: 22px;
  border-right: 1px solid var(--solo-border-light);
}

.score-readout {
  display: flex;
  align-items: baseline;
  gap: 6px;
}

.score-num {
  font-size: 42px;
  font-weight: 700;
  line-height: 1;
  letter-spacing: -0.03em;
  font-variant-numeric: tabular-nums;
  color: var(--solo-text-primary);
}

.score-unit {
  font-size: 13px;
  color: var(--solo-text-muted);
  font-variant-numeric: tabular-nums;
}

.status-dot {
  width: 6px;
  height: 6px;
  border-radius: var(--solo-radius-pill);
  background: currentColor;
  flex-shrink: 0;
}

.level-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  align-self: flex-start;
  font-size: 12px;
  font-weight: 600;
  padding: 4px 10px;
  border-radius: var(--solo-radius-pill);
  background: var(--solo-bg-soft);
  color: var(--solo-text-secondary);
}

.level-pill.pill-danger {
  background: var(--solo-expense-bg);
  color: var(--solo-expense);
}

.level-pill.pill-warning {
  background: var(--solo-warning-bg);
  color: var(--solo-warning);
}

.level-pill.pill-healthy {
  background: var(--solo-income-bg);
  color: var(--solo-income);
}

.score-scale {
  margin-top: 2px;
}

.scale-track {
  height: 4px;
  background: var(--solo-border-light);
  border-radius: var(--solo-radius-pill);
  overflow: hidden;
}

.scale-fill {
  height: 100%;
  border-radius: var(--solo-radius-pill);
  background: var(--solo-text-muted);
}

.scale-fill.fill-danger {
  background: var(--solo-expense);
}

.scale-fill.fill-warning {
  background: var(--solo-warning);
}

.scale-fill.fill-healthy {
  background: var(--solo-income);
}

.scale-ticks {
  display: flex;
  justify-content: space-between;
  margin-top: 4px;
  font-size: 11px;
  color: var(--solo-text-muted);
  font-variant-numeric: tabular-nums;
}

.gauge-metrics {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 8px;
  margin-top: auto;
  padding-top: 10px;
  border-top: 1px solid var(--solo-border-light);
}

.gm-item {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.gm-item span {
  font-size: 11px;
  color: var(--solo-text-muted);
}

.gm-item strong {
  font-size: 14px;
  font-weight: 650;
  font-variant-numeric: tabular-nums;
  color: var(--solo-text-primary);
}

.gm-item strong.text-warn {
  color: var(--solo-warning);
}

.verdict-content {
  display: flex;
  flex-direction: column;
  justify-content: center;
  min-width: 0;
}

.section-kicker {
  font-size: 11.5px;
  font-weight: 600;
  color: var(--solo-text-muted);
  letter-spacing: 0.03em;
  margin-bottom: 6px;
}

.verdict-headline {
  font-size: 17px;
  font-weight: 650;
  color: var(--solo-text-primary);
  margin: 0 0 14px;
  line-height: 1.5;
  text-wrap: balance;
}

.urgent-strip {
  background: var(--solo-bg-soft);
  border: 1px solid var(--solo-border-light);
  border-radius: var(--solo-radius);
  padding: 12px 14px;
}

.urgent-tag {
  display: inline-block;
  font-size: 11.5px;
  font-weight: 600;
  color: var(--solo-primary);
  margin-bottom: 4px;
}

.urgent-strip p {
  margin: 0;
  font-size: 13.5px;
  line-height: 1.55;
  color: var(--solo-text-primary);
}

/* 外部审查双视角：统一容器 + 中间细竖线 */
.perspectives-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  margin-top: 16px;
  border: 1px solid var(--solo-border);
  border-radius: var(--solo-radius);
  background: var(--solo-bg-card);
  overflow: hidden;
}

.perspective-card {
  padding: 16px 18px;
}

.perspective-card + .perspective-card {
  border-left: 1px solid var(--solo-border-light);
}

.p-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  margin-bottom: 8px;
}

.p-title {
  font-weight: 650;
  font-size: 14px;
  color: var(--solo-text-primary);
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.tax-card .p-title i {
  color: var(--solo-expense);
}

.bank-card .p-title i {
  color: var(--solo-primary);
}

.p-badge {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 11.5px;
  font-weight: 600;
  padding: 2px 8px;
  border-radius: var(--solo-radius-pill);
  background: var(--solo-bg-soft);
  color: var(--solo-text-secondary);
}

.p-badge.risk-high,
.p-badge.credit-low {
  background: var(--solo-expense-bg);
  color: var(--solo-expense);
}

.p-badge.risk-medium,
.p-badge.credit-medium {
  background: var(--solo-warning-bg);
  color: var(--solo-warning);
}

.p-badge.risk-low,
.p-badge.credit-high {
  background: var(--solo-income-bg);
  color: var(--solo-income);
}

.perspective-card p {
  margin: 0;
  font-size: 13px;
  line-height: 1.6;
  color: var(--solo-text-secondary);
}

.p-chain {
  margin-top: 8px;
  font-size: 11.5px;
  font-family: var(--solo-font-mono);
  color: var(--solo-text-muted);
}

/* 四维健康刻度条 */
.dimensions-strip {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  margin-top: 14px;
  border: 1px solid var(--solo-border);
  border-radius: var(--solo-radius);
  background: var(--solo-bg-page);
  overflow: hidden;
}

.dim-tile {
  padding: 12px 14px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.dim-tile + .dim-tile {
  border-left: 1px solid var(--solo-border-light);
}

.dim-tile-head {
  display: flex;
  justify-content: space-between;
  align-items: baseline;
  gap: 6px;
}

.dim-name {
  font-size: 12px;
  font-weight: 600;
  color: var(--solo-text-secondary);
}

.dim-score {
  font-size: 13px;
  font-weight: 700;
  font-variant-numeric: tabular-nums;
}

.dim-CRITICAL {
  color: var(--solo-expense);
}

.dim-WARNING {
  color: var(--solo-warning);
}

.dim-HEALTHY {
  color: var(--solo-income);
}

.dim-NA,
.dim-UNKNOWN {
  color: var(--solo-text-muted);
}

.dim-bar-track {
  height: 3px;
  border-radius: var(--solo-radius-pill);
  background: var(--solo-border);
  overflow: hidden;
}

.dim-bar-fill {
  height: 100%;
  border-radius: var(--solo-radius-pill);
}

.bar-CRITICAL {
  background: var(--solo-expense);
}

.bar-WARNING {
  background: var(--solo-warning);
}

.bar-HEALTHY {
  background: var(--solo-income);
}

.bar-NA,
.bar-UNKNOWN {
  background: var(--solo-border);
}

.dim-tile p {
  margin: 0;
  font-size: 11.5px;
  color: var(--solo-text-muted);
  line-height: 1.45;
}

/* 重点核查与整改事项 */
.flags-section {
  margin-top: 24px;
}

.section-header-row {
  display: flex;
  justify-content: space-between;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 12px;
}

.section-header-row h3 {
  font-size: 16px;
  font-weight: 650;
  margin: 0;
  color: var(--solo-text-primary);
}

.section-sub-note {
  font-size: 12px;
  color: var(--solo-text-muted);
}

.flags-list {
  display: grid;
  gap: 12px;
}

.flag-card {
  border: 1px solid var(--solo-border);
  border-radius: var(--solo-radius);
  padding: 16px 18px;
  background: var(--solo-bg-card);
}

.flag-head {
  display: flex;
  align-items: center;
  gap: 8px 10px;
  flex-wrap: wrap;
  margin-bottom: 10px;
}

.finding-index {
  font-family: var(--solo-font-mono);
  font-size: 11.5px;
  font-weight: 700;
  font-variant-numeric: tabular-nums;
  padding: 2px 6px;
  border-radius: var(--solo-radius-sm);
  background: var(--solo-bg-soft);
  color: var(--solo-text-secondary);
}

.sev-badge {
  font-size: 11.5px;
  font-weight: 600;
  padding: 2px 8px;
  border-radius: var(--solo-radius-sm);
  background: var(--solo-warning-bg);
  color: var(--solo-warning);
}

.sev-badge.sev-CRITICAL {
  background: var(--solo-expense-bg);
  color: var(--solo-expense);
}

.sev-badge.sev-LOW {
  background: var(--solo-bg-soft);
  color: var(--solo-text-secondary);
}

.flag-head h4 {
  margin: 0;
  font-size: 15px;
  font-weight: 650;
  color: var(--solo-text-primary);
  flex: 1;
}

.flag-amount {
  font-size: 13px;
  font-weight: 650;
  font-variant-numeric: tabular-nums;
  color: var(--solo-text-primary);
}

.exposure-callout {
  margin: 0 0 10px;
  font-size: 12.5px;
  font-weight: 600;
  color: var(--solo-expense);
  background: var(--solo-expense-bg);
  padding: 6px 10px;
  border-radius: var(--solo-radius-sm);
  display: flex;
  align-items: center;
  gap: 6px;
}

.flag-body-grid {
  display: grid;
  gap: 8px;
  margin-bottom: 10px;
}

.flag-kv {
  display: grid;
  grid-template-columns: 64px minmax(0, 1fr);
  gap: 10px;
  align-items: baseline;
}

.kv-label {
  font-size: 12px;
  font-weight: 600;
  color: var(--solo-text-muted);
}

.flag-desc,
.flag-fix {
  margin: 0;
  font-size: 13px;
  line-height: 1.6;
  max-width: 72ch;
}

.flag-desc {
  color: var(--solo-text-secondary);
}

.flag-fix {
  color: var(--solo-text-primary);
}

.flag-foot {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  padding-top: 10px;
  border-top: 1px solid var(--solo-border-light);
}

.legal-basis {
  font-size: 12px;
  color: var(--solo-text-muted);
}

.flag-cta {
  border: 0;
  background: transparent;
  color: var(--solo-primary);
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
  padding: 0;
}

.flag-cta:hover {
  color: var(--solo-primary-light);
  text-decoration: underline;
}

.clean-pass-card {
  display: flex;
  align-items: center;
  gap: 14px;
  padding: 16px 18px;
  border-radius: var(--solo-radius);
  background: var(--solo-income-bg);
  color: var(--solo-income);
}

.clean-pass-card i {
  font-size: 24px;
}

.clean-pass-card p {
  margin: 4px 0 0;
  font-size: 13px;
  color: var(--solo-text-secondary);
}

/* 专业规则核查明细表 */
.tech-details {
  margin-top: 20px;
  border: 1px solid var(--solo-border);
  border-radius: var(--solo-radius);
  background: var(--solo-bg-card);
  overflow: hidden;
}

.tech-details summary {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 12px 16px;
  background: var(--solo-bg-soft);
  font-size: 13px;
  font-weight: 600;
  color: var(--solo-text-primary);
  cursor: pointer;
  list-style: none;
}

.summary-meta {
  font-size: 12px;
  font-weight: 500;
  font-variant-numeric: tabular-nums;
  color: var(--solo-text-muted);
}

.checks-table-wrap {
  overflow-x: auto;
}

.checks-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12.5px;
}

.checks-table th {
  text-align: left;
  padding: 9px 14px;
  font-size: 11.5px;
  font-weight: 600;
  color: var(--solo-text-muted);
  background: var(--solo-bg-page);
  border-top: 1px solid var(--solo-border-light);
  border-bottom: 1px solid var(--solo-border);
}

.checks-table td {
  padding: 9px 14px;
  border-bottom: 1px solid var(--solo-border-light);
  vertical-align: top;
  line-height: 1.5;
}

.checks-table tr:last-child td {
  border-bottom: 0;
}

.check-code {
  font-family: var(--solo-font-mono);
  font-weight: 600;
  font-variant-numeric: tabular-nums;
  color: var(--solo-text-secondary);
  white-space: nowrap;
}

.check-name {
  font-weight: 600;
  color: var(--solo-text-primary);
  white-space: nowrap;
}

.check-status {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-weight: 600;
  white-space: nowrap;
}

.st-PASS {
  color: var(--solo-income);
}

.st-RISK {
  color: var(--solo-expense);
}

.st-NA,
.st-UNKNOWN {
  color: var(--solo-text-muted);
}

.check-obs {
  color: var(--solo-text-secondary);
}

/* 底部单一转化条 */
.workpaper-cta-band {
  margin-top: 22px;
  padding: 18px 20px;
  border-radius: var(--solo-radius);
  background: var(--solo-bg-blue-soft);
  border: 1px solid var(--solo-border);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 18px;
  flex-wrap: wrap;
}

.cta-band-copy {
  flex: 1;
  min-width: 240px;
}

.cta-band-copy strong {
  display: block;
  font-size: 14.5px;
  font-weight: 650;
  color: var(--solo-text-primary);
  margin-bottom: 4px;
}

.cta-band-copy p {
  margin: 0;
  font-size: 13px;
  line-height: 1.55;
  color: var(--solo-text-secondary);
}

.primary-convert-btn {
  border: 0;
  background: var(--solo-primary);
  color: var(--solo-bg-card);
  padding: 10px 18px;
  border-radius: var(--solo-radius-control);
  font-size: 13.5px;
  font-weight: 600;
  cursor: pointer;
  white-space: nowrap;
  transition: background-color 0.15s ease, transform 0.1s ease;
}

.primary-convert-btn:hover {
  background: var(--solo-primary-light);
}

.primary-convert-btn:active {
  background: var(--solo-primary-dark);
  transform: translateY(1px);
}

.disclaimer {
  margin: 16px 0 0;
  padding: 12px 14px;
  background: var(--solo-bg-soft);
  border-radius: var(--solo-radius);
  font-size: 12px;
  color: var(--solo-text-muted);
  line-height: 1.6;
}

@media (max-width: 720px) {
  .scan-main {
    padding: 20px 14px 56px;
  }

  .scan-card,
  .audit-workpaper {
    padding: 18px;
  }

  .summary-stats,
  .perspectives-grid,
  .dimensions-strip {
    grid-template-columns: 1fr;
  }

  .verdict-hero {
    grid-template-columns: 1fr;
    gap: 16px;
  }

  .score-gauge {
    padding-right: 0;
    padding-bottom: 16px;
    border-right: 0;
    border-bottom: 1px solid var(--solo-border-light);
  }

  .perspective-card + .perspective-card,
  .dim-tile + .dim-tile {
    border-left: 0;
    border-top: 1px solid var(--solo-border-light);
  }

  .flag-kv {
    grid-template-columns: 1fr;
    gap: 3px;
  }
}
</style>
