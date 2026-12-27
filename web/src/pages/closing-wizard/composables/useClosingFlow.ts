/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */
/**
 * 结账域（closing-wizard Step 3→5）：执行结账（含批量过账合并路径）、已结账
 * 指标拉取、AI 财务官诊断、下载提示。从 index.vue 拆出。
 *
 * 依赖注入口径：阻断判断（工资/零申报月/对账风险/批量过账）与期间状态
 * （periodCloseChecks/currentStep）由父页传入 Ref 或回调——结账是各域的
 * 汇合点，判定权仍归各域所有，本模块只编排与请求。
 */
import { getCurrentScope, onScopeDispose, ref, type Ref } from 'vue'
import { useDialog, useMessage } from 'naive-ui'
import apiClient from '@/api/client'
import { createLedgerPdfArchive } from '@/api/backup'
import { downloadCfoReportPdf, getAIDiagnosis, getCachedAIDiagnosis, getIncomeStatement, type CfoDiagnosisReport } from '@/api/report'
import { getTodos } from '@/api/todo'
import { syncTodoBadgeIfActive } from '@/stores/todoBadge'
import { buildClosingTodoSummary, type ClosingTodoSummary } from '@/utils/closingTodos'
import { shouldPollCfoDiagnosis, startCfoDiagnosisPolling } from '@/utils/cfoDiagnosisPolling'
import { getClosingReadiness, canBatchPostDrafts, summarizeClosedIncomeStatement } from '@/utils/closingReadiness'
import { reportErrorToast } from '@/utils/errorPresenter'
import { saveBlobFile } from '@/utils/download'
import { offerRescue } from '@/composables/useRescue'
import { refreshClosingStatus } from '@/composables/useClosingStatus'
import type { useEntryStore } from '@/stores/entry'

export function useClosingFlow(options: {
  month: Ref<string>
  currentStep: Ref<number>
  periodCloseChecks: Ref<any>
  hasBlockingPayroll: Ref<boolean>
  isZeroRecordMonth: Ref<boolean>
  confirmZeroActivity: Ref<boolean>
  loadReconciliationHealth: () => Promise<void>
  /** getter：规避 setup 声明顺序（对账域 computed 声明晚于本模块实例化） */
  hasBlockingReconciliationRisk: () => boolean
  pendingEntryCount?: () => number
  entryStore: ReturnType<typeof useEntryStore>
}) {
  const {
    month, currentStep, periodCloseChecks, hasBlockingPayroll, isZeroRecordMonth,
    confirmZeroActivity, loadReconciliationHealth, hasBlockingReconciliationRisk,
    pendingEntryCount, entryStore,
  } = options
  const message = useMessage()
  const dialog = useDialog()

  const closed = ref(false)
  const closingLoading = ref(false)
  const reportLoading = ref(false)
  const monthlyIncome = ref(0)
  const monthlyExpense = ref(0)
  const netProfit = ref(0)
  const monthlyInterestIncome = ref(0)
  const cfoDiagnosis = ref<CfoDiagnosisReport | null>(null)
  const diagnosisLoading = ref(false)
  const cfoPdfLoading = ref(false)
  // 本次结账自动生成的期末损益结转凭证号（完成页持久展示，不只靠瞬时 toast）
  const closingVoucherRefs = ref<string[]>([])
  // 本次结账减免的增值税及免税凭证号
  const vatExemptAmount = ref(0)
  const vatExemptVoucherRefs = ref<string[]>([])
  // 结账成功页「结账后待办」卡的摘要数据（只读展示，不做卡内办结）
  const closingTodos = ref<ClosingTodoSummary>({ pendingCount: 0, topItems: [] })

  const canBatchPostAndClose = () => canBatchPostDrafts(periodCloseChecks.value)

  // 结账后自动拉取报表指标（免费）；AI 诊断每次都是一次 LLM 调用，
  // 改为用户在诊断卡片上手动点击生成，避免每次打开已结账月份都烧 token
  async function fetchClosedMetrics() {
    try {
      const statement = await getIncomeStatement(month.value, 'summary')
      const summary = summarizeClosedIncomeStatement(statement)
      monthlyIncome.value = summary.monthlyIncome
      monthlyExpense.value = summary.monthlyExpense
      netProfit.value = summary.netProfit
      monthlyInterestIncome.value = summary.interestIncome
    } catch {
      // ignore
    }
  }

  async function getFinancialContentWarning() {
    if (isZeroRecordMonth.value) {
      return {
        title: `${month.value} 尚无业务记录`,
        content: '本月凭证、银行流水和发票均为空。若您还没有录入或导入本月业务，建议先返回检查；继续结账后，本期将按零收支锁定归档。',
      }
    }
    // 过账与关账合并后，未关账月的草稿在点关账时才会随事务过账，
    // 已过账口径的利润表此时为 0 属正常现象，不再误报「收入和支出均为 0」。
    if (canBatchPostAndClose()) {
      return null
    }

    try {
      const statement = await getIncomeStatement(month.value, 'summary')
      const detailRows = Array.isArray(statement?.rows)
        ? statement.rows.filter(row => !row.isSubtotal)
        : []
      if (detailRows.length === 0) {
        return {
          title: `${month.value} 利润表暂无明细`,
          content: '系统没有读取到本月利润表明细。若您还没有录入或过账本月业务，建议先返回检查；继续结账后，本期账册将锁定归档。',
        }
      }
      const allZero = detailRows.every((row) =>
        Math.abs(Number(row.values?.current || 0)) < 0.005
      )
      return allZero ? {
        title: `${month.value} 收入和支出均为 0`,
        content: '系统检查到本月利润表中的收入、成本和费用均为 0。若您还没有录入或过账本月业务，建议先返回检查；继续结账后，本期将按零收支锁定归档。',
      } : null
    } catch {
      // 无法核实利润表时先提醒，避免接口异常让全零账目直接结账。
      return {
        title: `${month.value} 利润表暂时无法核对`,
        content: '系统暂时无法确认本月收入和支出是否已录入。请先检查本月业务；若确认无需补录，仍可继续结账并锁定归档。',
      }
    }
  }

  // 结账后待办摘要：给成功页待办卡取数。与 fetchClosedMetrics 同一原则——
  // 引导可以失灵但不能挡住主流程，失败时静默置空，卡片整块不渲染
  async function fetchClosingTodos() {
    try {
      const resp = await getTodos()
      const todos = resp.todos || []
      syncTodoBadgeIfActive(todos)
      closingTodos.value = buildClosingTodoSummary(todos)
    } catch {
      closingTodos.value = { pendingCount: 0, topItems: [] }
    }
  }

  let stopCfoDiagnosisPolling: (() => void) | null = null

  function cancelDiagnosisPolling() {
    stopCfoDiagnosisPolling?.()
    stopCfoDiagnosisPolling = null
  }

  function applyDiagnosisReport(report: CfoDiagnosisReport, requestMonth: string) {
    if (month.value !== requestMonth) return
    cfoDiagnosis.value = report
    if (!shouldPollCfoDiagnosis(report)) return
    cancelDiagnosisPolling()
    const stop = startCfoDiagnosisPolling(requestMonth, (next) => {
      if (month.value !== requestMonth) {
        stop()
        return
      }
      cfoDiagnosis.value = next
    })
    stopCfoDiagnosisPolling = stop
  }

  if (getCurrentScope()) {
    onScopeDispose(cancelDiagnosisPolling)
  }

  // 已结账月静默拉取已缓存的 CFO 诊断（只读查库，绝不消耗 LLM 额度）
  async function fetchCachedDiagnosis() {
    cancelDiagnosisPolling()
    const requestMonth = month.value
    try {
      const res = await getCachedAIDiagnosis(requestMonth)
      if (month.value !== requestMonth) return
      const report = res?.exists && res.report ? res.report : null
      if (report) {
        applyDiagnosisReport(report, requestMonth)
      } else {
        cfoDiagnosis.value = null
      }
    } catch {
      if (month.value !== requestMonth) return
      cfoDiagnosis.value = null
    }
  }

  async function generateDiagnosis(forceRefresh = false): Promise<boolean> {
    if (diagnosisLoading.value) return false
    cancelDiagnosisPolling()
    const requestMonth = month.value
    diagnosisLoading.value = true
    try {
      const report = await getAIDiagnosis(requestMonth, forceRefresh)
      if (month.value !== requestMonth) return false
      applyDiagnosisReport(report, requestMonth)
      return true
    } catch (err) {
      reportErrorToast(message, err, 'AI 诊断生成失败，请稍后重试')
      return false
    } finally {
      diagnosisLoading.value = false
    }
  }

  async function downloadCfoPdf() {
    if (cfoPdfLoading.value) return
    cfoPdfLoading.value = true
    try {
      const blob = await downloadCfoReportPdf(month.value)
      saveBlobFile(blob, `CFO经营简报_${month.value}.pdf`)
      message.success('月度 CFO 经营简报 PDF 已导出')
    } catch (err) {
      reportErrorToast(message, err, '导出 CFO 简报 PDF 失败')
    } finally {
      cfoPdfLoading.value = false
    }
  }

  // Perform Month-end Closing and lock period
  async function runClosing(confirmedZeroClose: boolean = false) {
    if (hasBlockingPayroll.value) {
      currentStep.value = 2
      message.warning('本月在职员工工资尚未完成计提，请先计提后再结账（发放可延至次月）。')
      return
    }
    const pendingCount = pendingEntryCount?.() ?? 0
    if (pendingCount > 0) {
      currentStep.value = 2
      message.warning(`还有 ${pendingCount} 笔单据待确认款项去向，请先确认后再结账。`)
      return
    }
    if (isZeroRecordMonth.value && !confirmZeroActivity.value) {
      message.warning('本月尚未录入任何账目记录。若确认本月无经营业务，请先勾选确认零申报。')
      return
    }
    if (closingLoading.value) return

    closingLoading.value = true
    try {
      if (confirmedZeroClose !== true) {
        const warning = await getFinancialContentWarning()
        if (warning) {
          dialog.warning({
            ...warning,
            positiveText: '仍要继续结账',
            negativeText: '返回检查',
            onPositiveClick: () => { void runClosing(true) },
          })
          return
        }
      }

      await loadReconciliationHealth()
      if (hasBlockingReconciliationRisk()) {
        currentStep.value = 2
        message.warning('仍有高风险流水认领问题，请先处理后再结账。')
        return
      }

      const checks: any = await apiClient.get(`/api/periods/${month.value}/close-checks`)
      periodCloseChecks.value = checks
      if (!checks.canClose && !canBatchPostAndClose()) {
        const blocking = getClosingReadiness(checks).filter(item => item.status === 'blocked')
        currentStep.value = 3
        message.warning(`还不能结账：${blocking.map(item => item.title).join('、')}`)
        return
      }
      if (!checks.snapshotHash) {
        currentStep.value = 3
        message.warning('结账预览已失效，请重新加载本月检查结果后再确认')
        periodCloseChecks.value = await apiClient.get(`/api/periods/${month.value}/close-checks`)
        return
      }

      // 幂等键交给 axios 拦截器按次生成：固定 key 会让反结账后的重新结账命中
      // 上一次成功响应的缓存，前端显示成功而实际未落库
      const result: any = await apiClient.post(`/api/periods/${month.value}/close`, {
        expectedSnapshotHash: checks.snapshotHash,
      })
      closed.value = result.status === 'closed' || result.periodStatus === 'closed'
      // 结账成功立即刷新共享徽标：侧栏已挂载时不能再等下一次页面刷新
      void refreshClosingStatus()
      periodCloseChecks.value = result
      currentStep.value = 3
      await entryStore.fetchEntries()
      await fetchClosedMetrics()
      // 待办卡不阻塞成功 toast，取到后自行填充
      void fetchClosingTodos()
      const postedCount = Number(result.autoPostedCount || 0)
      const closingRefs: string[] = Array.isArray(result.closingVoucherRefs) ? result.closingVoucherRefs.filter(Boolean) : []
      closingVoucherRefs.value = closingRefs
      vatExemptAmount.value = Number(result.vatExemptAmount || 0)
      vatExemptVoucherRefs.value = Array.isArray(result.vatExemptVoucherRefs) ? result.vatExemptVoucherRefs.filter(Boolean) : []
      const closingSuffix = closingRefs.length ? `（已自动生成期末损益结转凭证：${closingRefs.join('、')}）` : ''
      message.success(postedCount
        ? `🎉 已批量过账 ${postedCount} 张凭证并完成 ${month.value} 结账${closingSuffix}。`
        : `🎉 ${month.value} 结账成功！本期账册已锁定${closingSuffix}。`)
    } catch (err: any) {
      const detail = err?.response?.data?.detail
      if (detail?.code === 'CLOSE_CHECK_FAILED' && detail.context?.checks) {
        periodCloseChecks.value = { ...periodCloseChecks.value, checks: detail.context.checks, canClose: false }
        const reasons = Array.from(new Set(
          (Array.isArray(detail.context.checks) ? detail.context.checks : [])
            .filter((chk: any) => chk?.status === 'blocking' || chk?.uiStatus === 'blocked')
            .map((chk: any) => {
              const name = String(chk?.name || chk?.code || '').trim()
              const issues = Array.isArray(chk?.issues) ? chk.issues : []
              const firstIssue = issues.find((i: any) => i?.level === 'error')?.message
                || issues[0]?.message
                || issues[0]?.reason
                || chk?.message
              return [name, String(firstIssue || '').trim()].filter(Boolean).join('：')
            })
            .filter(Boolean),
        )).slice(0, 2)
        message.error(reasons.length
          ? `本月核验仍有阻断项（${reasons.join('；')}）；本次自动过账已一并回滚，请按检查结果处理后重试。`
          : '本月核验仍有阻断项；本次自动过账已一并回滚，请按检查结果处理后重试。')
      } else if (detail?.code === 'CLOSING_SNAPSHOT_STALE') {
        try {
          periodCloseChecks.value = await apiClient.get(`/api/periods/${month.value}/close-checks`)
        } catch {
          periodCloseChecks.value = null
        }
        currentStep.value = 3
        message.warning('账务数据在确认前发生了变化，本次没有结账。已刷新最新检查结果，请重新核对后再确认。', {
          duration: 7000,
        })
      } else if (detail?.code === 'REVIEW_REQUIRED') {
        // 救援层能定位到具体是哪张待复核，比这里一句笼统的话有用
        if (!offerRescue(err)) {
          message.error('本月有凭证需要其他复核人审批，本次过账和结账均未完成。')
        }
      } else {
        reportErrorToast(message, err, '结账失败，请检查阻断项')
      }
    } finally {
      closingLoading.value = false
    }
  }

  /**
   * 结账完成页的「导出 PDF 包」：真正生成月度电子账簿 PDF 并留痕归档。
   *
   * 此前这里只弹一句成功 toast，用户拿不到文件——归档入口必须落到真实请求，
   * 失败也要显式报错，不能假装成功。
   */
  async function downloadReport() {
    if (reportLoading.value) return
    const [yearText, monthText] = String(month.value || '').split('-')
    const year = Number(yearText)
    if (!year || !monthText) {
      message.error('无法识别当前结账月份，不能生成电子账簿 PDF')
      return
    }
    reportLoading.value = true
    try {
      const blob = await createLedgerPdfArchive({ year, month: month.value, scope: 'month' })
      saveBlobFile(blob, `电子账簿_${month.value}.pdf`)
      message.success('月度电子账簿 PDF 已生成并归档，可在「数据备份」中重新下载')
    } catch (err) {
      reportErrorToast(message, err, '生成电子账簿 PDF 失败')
    } finally {
      reportLoading.value = false
    }
  }

  return {
    closed,
    closingLoading,
    reportLoading,
    monthlyIncome,
    monthlyExpense,
    netProfit,
    monthlyInterestIncome,
    cfoDiagnosis,
    diagnosisLoading,
    cfoPdfLoading,
    closingVoucherRefs,
    vatExemptAmount,
    vatExemptVoucherRefs,
    closingTodos,
    fetchClosedMetrics,
    fetchClosingTodos,
    fetchCachedDiagnosis,
    generateDiagnosis,
    downloadCfoPdf,
    runClosing,
    downloadReport,
  }
}
