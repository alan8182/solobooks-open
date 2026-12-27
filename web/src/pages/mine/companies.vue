<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { computed, ref, onMounted, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { NAlert, NCard, NCheckbox, NButton, NModal, NForm, NFormItem, NInput, NPopconfirm, NSelect, NTag, NPopover, NTooltip, NDatePicker, useMessage, NSpace, NGrid, NGi } from 'naive-ui'
import { etaxRegionKey, etaxRegionSelectOptions } from '@/utils/etaxPortal'
import { applyLicensePrefill } from '@/utils/companyLicense'
import { canDeleteCompany, pickFallbackCompany } from '@/utils/companyDelete'
import { useAuthStore } from '@/stores/auth'
import { useCompanyStore } from '@/stores/company'
import {
  useCompanyCreateGuideStore,
  type CreateCompanySuccessGuide,
} from '@/stores/companyCreateGuide'
import { useGuideStateStore } from '@/stores/guideState'
import { useUsageStore } from '@/stores/usage'
import {
  updateCompany as apiUpdateCompany,
  deleteCompany as apiDeleteCompany,
  recognizeCompanyLicense,
  requestStepUp,
  updateProfile,
} from '@/api/auth'
import { deleteDemoCompany } from '@/api/setup'
import { leaveCompany } from '@/api/members'
import { maskPhone } from '@/utils/verificationCode'
import { useVerificationCodeSender } from '@/composables/useVerificationCodeSender'
import { listTaxRegistrations, type TaxRegistrationRow } from '@/api/tax-registration'
import { reportErrorToast, errorSummary } from '@/utils/errorPresenter'
import { restrictedIndustryFor, filterIndustryGroups } from '@/utils/industryTax'
import {
  ACQUISITION_SOURCE_OPTIONS,
  ACQUISITION_SOURCE_QUESTION,
  assessBookStartMonth,
  companyCreateLandingPath,
  createSuccessSwitchNotice,
  formatStartMonth,
  inferEntityTypeFromCompanyName,
  parseCompanyCreateQuery,
} from '@/utils/companyOnboarding'
import { getCurrentMonth } from '@/utils/format'
import BookStartMonthField from '@/components/business/BookStartMonthField.vue'
import {
  getIndustryTemplates,
  type IndustryTemplateItem,
} from '@/api/industryTemplates'
import type { CompanyInfo } from '@/api/types'
import { SoloEmpty } from '@/components/ui'
import { ROLE_LABELS, ROLE_TAG_TYPES, normalizeRole } from '@/utils/permissions'
import {
  bindCompanyToFirm,
  getCurrentCompanyBinding,
  unbindFirmClient,
  type CompanyFirmBindingResponse,
} from '@/api/firm'

const message = useMessage()
const route = useRoute()
const router = useRouter()
const authStore = useAuthStore()
const companyStore = useCompanyStore()
const guideStore = useGuideStateStore()
const usageStore = useUsageStore()

const companies = ref<CompanyInfo[]>([])
const maxCompanies = computed(() => usageStore.summary?.quota?.maxCompanies ?? null)
// 仅统计自己名下创建的企业，受邀协作的企业不占用创建上限
const ownedCompaniesCount = computed(
  () => companies.value.filter((c) => c.is_owner !== false && normalizeRole(c.role) === 'owner').length,
)
const companyLimitReached = computed(
  () => maxCompanies.value !== null && ownedCompaniesCount.value >= maxCompanies.value,
)
// Create dialog
function defaultCreateForm() {
  return {
    onboardingType: 'new' as 'new' | 'migration',
    name: '', type: '有限责任公司', taxpayerType: '小规模纳税人',
    // 开始记账月份默认当月，统一存该月 1 日
    startDate: `${getCurrentMonth()}-01` as string | null,
    incorporationDate: null as string | null,
    taxId: '',
    // 注册地：省份 / 省份|计划单列市。决定跳哪个省的电子税务局，建账时必填
    region: '',
    restrictedIndustry: 'no', industry: '', industryCode: '',
    industryTouched: false, legacyIndustryName: '',
    auditCollectionConfirmed: false,
  }
}
const showCreate = ref(false)
const createForm = ref(defaultCreateForm())
const creating = ref(false)
// 首次建账兜底来源单选：非强制、可一键跳过；已有来源后不再重复打扰
const selectedAcquisitionSource = ref('')
const acquisitionSkipped = ref(false)
const showAcquisitionQuestion = computed(
  () => !authStore.user?.acquisition_source && !acquisitionSkipped.value,
)

function toggleAcquisitionSource(value: string) {
  selectedAcquisitionSource.value = selectedAcquisitionSource.value === value ? '' : value
}

function skipAcquisitionQuestion() {
  acquisitionSkipped.value = true
  selectedAcquisitionSource.value = ''
}

// ---- 营业执照识别：只预填，落库仍走「创建主体」，用户核对后才提交 ----
// 本地状态下拉默认值「有限责任公司」不算用户的选择：只有亲手改过才保护
const createTypeTouched = ref(false)
// 注册地下拉是 filterable 的 naive-ui NSelect：程序赋值后偶发「值已写入、框里空白」
// （与下方行业下拉同一个渲染缺陷），用哨兵 key 强制重挂载。
const regionSelectSync = ref(0)
const licenseInput = ref<HTMLInputElement | null>(null)
const licenseBusy = ref(false)
const licenseError = ref('')
const licenseResult = ref<{
  tone: 'success' | 'warn'
  filled: string[]
  kept: string[]
  notices: string[]
} | null>(null)

function pickLicenseFile() {
  if (licenseBusy.value) return
  licenseInput.value?.click()
}

function resetLicenseState() {
  licenseBusy.value = false
  licenseError.value = ''
  licenseResult.value = null
  if (licenseInput.value) licenseInput.value.value = ''
}

async function runLicenseOcr(file: File) {
  licenseBusy.value = true
  licenseError.value = ''
  licenseResult.value = null
  try {
    const result = await recognizeCompanyLicense(file)
    const prefilled = applyLicensePrefill(
      { ...createForm.value, type: createTypeTouched.value ? createForm.value.type : '' },
      result,
    )
    // 识别不出受支持的主体类型时别把下拉清空：保留表单原值，提示里已要求手选
    if (!prefilled.form.type) prefilled.form.type = createForm.value.type
    createForm.value = prefilled.form
    // 执照已明确回填主体类型：锁定为已确认状态，避免后续微调公司名把执照类型改掉
    if (prefilled.filled.includes('主体类型')) createTypeTouched.value = true
    // 执照识别只回填成立日期，不再改动开始记账月份
    if (prefilled.filled.includes('注册地')) regionSelectSync.value++
    licenseResult.value = {
      tone: prefilled.notices.length ? 'warn' : 'success',
      filled: prefilled.filled,
      kept: prefilled.kept,
      notices: prefilled.notices,
    }
  } catch (err) {
    // 识别失败不阻塞新建主体：提示原因，用户照常手填
    licenseError.value = errorSummary(err, '识别失败，请换一张更清晰的照片，或直接手动填写')
  } finally {
    licenseBusy.value = false
  }
}

async function onLicensePicked(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0] || null
  // 清空 value：同一个文件重选一次也要能再次触发 change
  input.value = ''
  if (file) await runLicenseOcr(file)
}

function onLicenseDrop(event: DragEvent) {
  if (licenseBusy.value) return
  const file = event.dataTransfer?.files?.[0]
  if (file) void runLicenseOcr(file)
}

function selectOnboardingType(type: 'new' | 'migration') {
  createForm.value.onboardingType = type
}

function onIncorporationDateChange(value: string | null) {
  createForm.value.incorporationDate = value || null
}

function onCreateNameChange(value: string) {
  createForm.value.name = value
  if (createTypeTouched.value) return
  const inferred = inferEntityTypeFromCompanyName(value)
  if (!inferred) return
  if (createForm.value.type !== inferred) {
    createForm.value.type = inferred
    if (inferred === '有限责任公司') {
      createForm.value.auditCollectionConfirmed = false
    }
  }
}

function onCreateTypeChange(val: string) {
  createForm.value.type = val
  createTypeTouched.value = true
  if (val === '有限责任公司') {
    createForm.value.auditCollectionConfirmed = false
  }
}

const entityTypeAutoHint = computed(() => {
  if (createTypeTouched.value) return false
  const inferred = inferEntityTypeFromCompanyName(createForm.value.name)
  return inferred !== null && inferred === createForm.value.type
})
// 从建账引导（?create=new|migration）进入：创建后要切到新主体并去下一步，
// 与页面右上角「新增主体」的既有行为区分开。
const createFromOnboarding = ref(false)

type CreateSuccessState = CreateCompanySuccessGuide
const createSuccessState = ref<CreateSuccessState | null>(null)
const companyCreateGuideStore = useCompanyCreateGuideStore()

function handleNextAction(path: string) {
  // 切换失败时这些「下一步」页面都按当前账套工作；不先切过去就会重演数据落错账
  if (createSuccessState.value && !createSuccessState.value.switched) {
    message.warning('请先在主体列表切换到新账套，再进行后续操作')
    return
  }
  closeSuccessModal()
  router.push(path)
}

function closeSuccessModal() {
  showCreate.value = false
  createSuccessState.value = null
  companyCreateGuideStore.clear()
}

function openPricingSecurityFromCreate() {
  window.dispatchEvent(
    new CustomEvent('solo:open-pricing-security', { detail: { hideCreateCta: true } }),
  )
}

// Edit dialog
const showEdit = ref(false)
const editingId = ref('')
const editForm = ref({
  onboardingType: 'new' as 'new' | 'migration',
  name: '', type: '有限责任公司', taxpayerType: '小规模纳税人',
  startDate: null as string | null,
  incorporationDate: null as string | null,
  taxId: '',
  region: '',
  restrictedIndustry: 'no', industry: '', industryCode: '', vatFilingCycle: '' as string,
  businessIncomeIitFilingCycle: '' as string,
  industryTouched: false, legacyIndustryName: '',
  auditCollectionConfirmed: false,
})
const saving = ref(false)

const companyTypes = [
  { label: '有限责任公司', value: '有限责任公司' },
  { label: '个人独资企业', value: '个人独资企业' },
  { label: '个体工商户', value: '个体工商户' },
]

// 注册地选项按省分组，计划单列市（深圳/宁波/厦门/青岛/大连）单列
const regionOptions = etaxRegionSelectOptions()

/** 下拉值「省|市」拆成主体档案的两个字段；清空时两者都为空。 */
function regionPayload(key: string) {
  const [province, city] = String(key || '').split('|')
  return { province: province || '', city: city || '' }
}

/** 选定行业后自动判定「是否限制/禁止行业」（不再暴露手动选择框）。 */
function applyIndustryDefault(target: 'create' | 'edit', industryCode: string | null) {
  const code = (industryCode ?? '').trim()
  const template = industryTemplates.value.find(item => item.code === code)
  if (target === 'create') {
    createForm.value.industryCode = template?.code || ''
    createForm.value.industry = template?.name || ''
    createForm.value.legacyIndustryName = ''
    createForm.value.restrictedIndustry = template?.restrictedDefault ? 'yes' : 'no'
  } else {
    editForm.value.industryCode = template?.code || ''
    editForm.value.industry = template?.name || ''
    editForm.value.legacyIndustryName = ''
    editForm.value.restrictedIndustry = template?.restrictedDefault ? 'yes' : 'no'
  }
}

// naive-ui filterable 搜索后点选存在渲染缺陷：值已写入表单但父组件不重渲染，选择框显示空白。
// 实测点击选项后 toggle 任意父级 ref 都能让渲染恢复，故用哨兵计数器在每次选择后强制重渲染。
const industrySelectSync = ref(0)

function onIndustryChange(target: 'create' | 'edit', industryCode: string | null) {
  industrySelectSync.value++
  if (target === 'create') createForm.value.industryTouched = true
  else editForm.value.industryTouched = true
  applyIndustryDefault(target, industryCode)
}

function defaultRestrictedFor(target: 'create' | 'edit'): 'yes' | 'no' {
  const form = target === 'create' ? createForm.value : editForm.value
  const template = industryTemplates.value.find(item => item.code === form.industryCode)
  if (template) return template.restrictedDefault ? 'yes' : 'no'
  return restrictedIndustryFor(form.industry)
}

/** 恢复模板默认值（不改变用户已选择的行业本身）。 */
function restoreIndustryDefault(target: 'create' | 'edit') {
  if (target === 'create') createForm.value.restrictedIndustry = defaultRestrictedFor('create')
  else editForm.value.restrictedIndustry = defaultRestrictedFor('edit')
}

function bingSearchUrl(name: string) {
  return `https://cn.bing.com/search?q=${encodeURIComponent(name.trim())}`
}

type IndustryGroup = { label: string; children: string[]; hidden?: boolean }
const industryTemplates = ref<IndustryTemplateItem[]>([])
const industryLoading = ref(false)
const industryGroups = computed<IndustryGroup[]>(() => {
  const grouped = new Map<string, { children: IndustryTemplateItem[]; hidden: boolean }>()
  for (const item of industryTemplates.value) {
    const current = grouped.get(item.groupName) || { children: [], hidden: true }
    current.children.push(item)
    current.hidden = current.hidden && item.hidden
    grouped.set(item.groupName, current)
  }
  return [...grouped.entries()].map(([label, group]) => ({
    label,
    hidden: group.hidden,
    children: group.children
      .sort((a, b) => a.sortOrder - b.sortOrder)
      .map(item => item.name),
  }))
})

// 「显示全部行业」开关（新建/编辑共用）；默认只展示小微企业常见行业
const showAllIndustries = ref(false)

function buildIndustryOptions(selectedCode?: string) {
  const selectedTemplate = industryTemplates.value.find(item => item.code === selectedCode)
  const selectedName = selectedTemplate?.name || ''
  return [
    ...filterIndustryGroups(industryGroups.value, {
      showAll: showAllIndustries.value,
      selected: selectedName,
    }).map((g) => ({
      type: 'group' as const,
      label: g.label,
      key: g.label,
      children: g.children
        .map((name) => industryTemplates.value.find(candidate => candidate.name === name))
        .filter((item): item is IndustryTemplateItem => Boolean(item))
        .filter(item => showAllIndustries.value || !item.hidden || item.code === selectedCode)
        .map(item => ({ label: item.name, value: item.code })),
    })),
  ].filter(group => group.children.length > 0)
}

const createIndustryOptions = computed(() => buildIndustryOptions(createForm.value.industryCode))
const editIndustryOptions = computed(() => buildIndustryOptions(editForm.value.industryCode))

async function loadIndustryTemplates() {
  industryLoading.value = true
  try {
    industryTemplates.value = (await getIndustryTemplates()).items
    if (showEdit.value && !editForm.value.industryTouched) {
      const target = companies.value.find(co => co.company_id === editingId.value)
      if (target) syncEditIndustryFromCompany(target)
    }
  } catch {
    message.warning('行业模板加载失败，暂时保留当前已选行业')
  } finally {
    industryLoading.value = false
  }
}

// 税费种认定表同步后，申报周期由认定表接管：这两个手填字段降级为「未同步时的兜底」，
// 留着可编辑只会让用户以为改这里能改征期，实际改了不生效。
// 接管后直接隐藏整块：只读一句「由认定表决定」对用户没有动作价值，要改就去税费种认定页。
// 接管判定与后端 effective_vat_cycle / effective_iit_cycle 对齐：按申报表组、
// 只认生效行里的月/季周期，避免「只录了个税认定时增值税字段也被禁用」的错位。
function groupCycleSynced(rows: TaxRegistrationRow[], group: string): boolean {
  return rows.some(
    (row) =>
      row.status === 'active' &&
      row.returnGroup === group &&
      (row.filingCycle === 'month' || row.filingCycle === 'quarter'),
  )
}

const vatCycleSynced = ref(false)
const iitCycleSynced = ref(false)

onMounted(async () => {
  // 建账成功会自动切换账套，PageTabs 推进 scopeEpoch 把本页重挂载；引导先托管在
  // 页面外，重挂后的新实例在这里取回并重新打开，否则用户什么提示都看不到。
  const heldGuide = companyCreateGuideStore.take()
  if (heldGuide) {
    createSuccessState.value = heldGuide
    showCreate.value = true
  }
  loadCompanies()
  if (authStore.currentCompanyId) {
    void loadCurrentFirmBinding(true)
  }
  void usageStore.ensureLoaded().catch(() => {})
  await Promise.all([
    loadIndustryTemplates(),
    (async () => {
      try {
        const result = await listTaxRegistrations()
        vatCycleSynced.value = groupCycleSynced(result.items, 'vat')
        iitCycleSynced.value = groupCycleSynced(result.items, 'business_income_iit_prepay')
      } catch {
        // 认定表读取失败不影响主体信息编辑，仅退化为可编辑
      }
    })(),
  ])
  // 深链 ?edit=<companyId>：供启用日期校验的引导弹窗直达编辑表单
  const editId = typeof route.query.edit === 'string' ? route.query.edit : ''
  if (editId) {
    const target = companies.value.find((co) => co.company_id === editId)
    if (target) openEdit(target)
  }
  applyCreateQuery()
})

// 页面会被 KeepAlive 缓存：从对话页再次带着 ?create= 进来时不会重新 mount，需监听 query
watch(
  () => route.query.create,
  () => applyCreateQuery(),
)

// 弹窗关闭（取消/完成）后复位建账引导标记，避免下次从「新增主体」按钮进来时
// 仍被当成引导入口，创建完又把用户带去建账落点。已填内容保留，取消不丢输入。
watch(showCreate, (visible) => {
  if (visible) return
  resetLicenseState()
  createFromOnboarding.value = false
  createForm.value.onboardingType = 'new'
  createSuccessState.value = null
  selectedAcquisitionSource.value = ''
  acquisitionSkipped.value = false
  companyCreateGuideStore.clear()
})

/** 对话页建账卡片 / 首次引导的深链：直接打开「新增主体」并预设建账场景。 */
function applyCreateQuery() {
  const intent = parseCompanyCreateQuery(route.query.create)
  if (!intent) return
  selectOnboardingType(intent)
  createFromOnboarding.value = true
  showCreate.value = true
  // 消费一次即清掉参数，避免刷新或返回时反复弹窗
  const restQuery = { ...route.query }
  delete restQuery.create
  router.replace({ path: route.path, query: restQuery })
}

function loadCompanies() {
  if (authStore.user) {
    companies.value = authStore.user.companies || []
    companyStore.setCompanies(companies.value)
  }
}

const leavingCompanyId = ref<string | null>(null)

async function handleLeaveCompany(co: CompanyInfo) {
  if (leavingCompanyId.value) return
  leavingCompanyId.value = co.company_id
  try {
    await leaveCompany(co.company_id)
    await authStore.fetchProfile()
    loadCompanies()
    message.success(`已退出「${co.name}」协作`)
  } catch (err) {
    reportErrorToast(message, err, '退出协作失败')
  } finally {
    leavingCompanyId.value = null
  }
}

function isCurrent(id: string) {
  return id === authStore.currentCompanyId
}

async function handleSelect(co: CompanyInfo) {
  if (isCurrent(co.company_id)) return
  try {
    await authStore.switchCompanyContext(co.company_id)
    message.success(`已切换到 ${co.name}`)
  } catch {
    message.error('切换失败')
  }
}

async function handleCreate() {
  if (creating.value) return
  if (!createForm.value.name.trim()) {
    message.warning('请输入公司名称')
    return
  }
  // 税号是申报作业包和报表报送的必填项，建账时就要求填全，避免建完再补、报税时被拦。
  if (!createForm.value.taxId.trim()) {
    message.warning('请输入纳税人识别号')
    return
  }
  const startIssue = assessBookStartMonth({
    startDate: createForm.value.startDate,
    incorporationDate: createForm.value.incorporationDate,
    onboardingType: createForm.value.onboardingType,
  })
  if (startIssue?.level === 'block') {
    message.warning(startIssue.message)
    return
  }
  const rawTaxId = createForm.value.taxId.trim().toUpperCase()
  if (!/^[0-9A-Z]{15}$|^[0-9A-Z]{17}$|^[0-9A-Z]{18}$|^[0-9A-Z]{20}$/.test(rawTaxId)) {
    message.warning('纳税人识别号格式不正确（15/17/18/20 位字母数字）')
    return
  }
  // 注册地决定去哪个省的电子税务局；建账时问一次，以后就不用再选
  if (!createForm.value.region) {
    message.warning('请选择公司注册地（营业执照登记机关所在省市）')
    return
  }
  if (createForm.value.type !== '有限责任公司' && !createForm.value.auditCollectionConfirmed) {
    message.warning('请确认本主体为查账征收（定期定额/核定征收暂不适用）')
    return
  }
  await submitCreate(rawTaxId)
}

async function submitCreate(rawTaxId: string) {
  const wasDemo = authStore.companies.find((co) => co.company_id === authStore.currentCompanyId)?.isDemo === true
  const fromOnboarding = createFromOnboarding.value
  const onboardingType = createForm.value.onboardingType
  // 落点要带启用月，重置表单前先留住
  const startDate = createForm.value.startDate
  const chosenAcquisitionSource = selectedAcquisitionSource.value.trim()
  // 建账即切换：创建账套的本意就是开始用它。2026-11-21 事故里「主体管理直接
  // 新建正式账套」不切换，用户带着旧账套的心智去结账、同步税费种认定，数据落错账。
  const prevCompanyName =
    authStore.companies.find((co) => co.company_id === authStore.currentCompanyId)?.name ?? null
  creating.value = true
  try {
    const company = await companyStore.create({
      onboardingType: createForm.value.onboardingType,
      name: createForm.value.name,
      type: createForm.value.type,
      taxpayerType: createForm.value.taxpayerType,
      taxId: rawTaxId,
      ...regionPayload(createForm.value.region),
      restrictedIndustry: createForm.value.restrictedIndustry === 'yes',
      startDate: createForm.value.startDate || undefined,
      incorporationDate: createForm.value.incorporationDate || undefined,
      industryCode: createForm.value.industryCode || undefined,
      taxCollectionMethod: createForm.value.type !== '有限责任公司' ? 'audit' : undefined,
    })
    if (chosenAcquisitionSource) {
      await updateProfile({ acquisition_source: chosenAcquisitionSource })
        .then(() => {
          if (authStore.user) {
            authStore.user.acquisition_source = chosenAcquisitionSource
          }
        })
        .catch(() => {
          // 客户来源为兜底统计字段，上报失败绝不阻断主体创建流程
        })
    }
    let switched = false
    // 自动切换账套会让 PageTabs 推进 scopeEpoch、把本页重挂载，页面内的成功面板会被
    // 一起冲掉。先把引导托管到页面外，重挂后由 onMounted 取回并重新打开。
    const successGuide: CreateSuccessState = {
      companyId: company.company_id,
      name: company.name,
      onboardingType,
      startDate,
      switched: true,
      prevCompanyName,
    }
    if (!fromOnboarding) companyCreateGuideStore.hold(successGuide)
    try {
      await authStore.switchCompanyContext(company.company_id)
      switched = true
    } catch {
      // 主体已经建好了，切换失败不能再报「创建失败」；弹窗会明确告知仍停留在哪个账套
      message.warning('主体已创建，但自动切换失败，请在主体列表里手动切换')
    }
    loadCompanies()
    void usageStore.ensureLoaded(true).catch(() => {})
    message.success(wasDemo && switched ? '已创建正式账套并切换生效' : '创建成功')
    if (fromOnboarding && switched) {
      showCreate.value = false
      createForm.value = defaultCreateForm()
      createTypeTouched.value = false
      createFromOnboarding.value = false
      await router.push(companyCreateLandingPath(onboardingType, startDate))
    } else {
      const finalGuide: CreateSuccessState = { ...successGuide, switched }
      createSuccessState.value = finalGuide
      // 切换失败不会重挂载，把托管态同步成真实结果，避免下次进页面读到「已切换」
      if (!fromOnboarding && !switched) companyCreateGuideStore.hold(finalGuide)
      createForm.value = defaultCreateForm()
      createTypeTouched.value = false
    }
  } catch (err) {
    reportErrorToast(message, err, '创建失败')
  } finally {
    creating.value = false
  }
}

function syncEditIndustryFromCompany(co: CompanyInfo) {
  const template = industryTemplates.value.find(item =>
    (co.industryCode && item.code === co.industryCode)
    || (!co.industryCode && co.industry && item.name === co.industry),
  )
  editForm.value.industryCode = template?.code || ''
  editForm.value.industry = template?.name || co.industry || ''
  editForm.value.legacyIndustryName = !template && co.industry ? co.industry : ''
  if (co.restrictedIndustry === undefined || co.restrictedIndustry === null) {
    editForm.value.restrictedIndustry = template
      ? (template.restrictedDefault ? 'yes' : 'no')
      : restrictedIndustryFor(co.industry)
  }
}

function openEdit(co: CompanyInfo) {
  editingId.value = co.company_id
  editForm.value = {
    onboardingType: (co.onboardingType === 'migration' ? 'migration' : 'new'),
    name: co.name || '',
    type: co.type || '有限责任公司',
    taxpayerType: co.taxpayerType || '小规模纳税人',
    startDate: co.startDate || null,
    incorporationDate: co.incorporationDate || null,
    taxId: co.taxId || '',
    region: etaxRegionKey(co.province, co.city),
    restrictedIndustry: co.restrictedIndustry === undefined || co.restrictedIndustry === null
      ? restrictedIndustryFor(co.industry)
      : (co.restrictedIndustry ? 'yes' : 'no'),
    industry: co.industry || '',
    industryCode: '',
    vatFilingCycle: co.vatFilingCycle || '',
    businessIncomeIitFilingCycle: co.businessIncomeIitFilingCycle || '',
    industryTouched: false,
    legacyIndustryName: '',
    auditCollectionConfirmed: co.taxCollectionMethod === 'audit' || (Boolean(co.type) && co.type !== '有限责任公司'),
  }
  syncEditIndustryFromCompany(co)
  showEdit.value = true
}

async function handleSaveEdit() {
  if (!editForm.value.name.trim()) {
    message.warning('请输入公司名称')
    return
  }
  if (!editForm.value.taxId.trim()) {
    message.warning('请输入纳税人识别号')
    return
  }
  if (!editForm.value.startDate) {
    message.warning('请填写启用日期（账套从此日开始记账）')
    return
  }
  if (editForm.value.incorporationDate && editForm.value.incorporationDate > editForm.value.startDate) {
    message.warning('公司成立日期不能晚于账套启用日期')
    return
  }
  const rawTaxId = editForm.value.taxId.trim().toUpperCase()
  if (rawTaxId && !/^[0-9A-Z]{15}$|^[0-9A-Z]{17}$|^[0-9A-Z]{18}$|^[0-9A-Z]{20}$/.test(rawTaxId)) {
    message.warning('纳税人识别号格式不正确（15/17/18/20 位字母数字）')
    return
  }
  if (editForm.value.type !== '有限责任公司' && !editForm.value.auditCollectionConfirmed) {
    message.warning('请确认本主体为查账征收（定期定额/核定征收暂不适用）')
    return
  }
  saving.value = true
  try {
    const industryChange = editForm.value.industryTouched
      ? { industryCode: editForm.value.industryCode || '' }
      : {}
    await apiUpdateCompany(editingId.value, {
      onboardingType: editForm.value.onboardingType,
      name: editForm.value.name,
      type: editForm.value.type,
      taxpayerType: editForm.value.taxpayerType,
      taxId: rawTaxId,
      ...regionPayload(editForm.value.region),
      restrictedIndustry: editForm.value.restrictedIndustry === 'yes',
      startDate: editForm.value.startDate || undefined,
      // 可选字段要能清空：undefined 会被 JSON 丢掉，后端就收不到删除意图
      incorporationDate: editForm.value.incorporationDate || '',
      vatFilingCycle: editForm.value.vatFilingCycle || undefined,
      businessIncomeIitFilingCycle: editForm.value.businessIncomeIitFilingCycle || undefined,
      taxCollectionMethod: editForm.value.type !== '有限责任公司' ? 'audit' : '',
      ...industryChange,
    })
    // Refresh profile to get updated company list
    await authStore.fetchProfile()
    loadCompanies()
    void usageStore.ensureLoaded(true).catch(() => {})
    showEdit.value = false
    message.success('已保存')
  } catch (err) {
    reportErrorToast(message, err, '保存失败')
  } finally {
    saving.value = false
  }
}

// ---- 删除主体：正式主体三步确认；演示账套单步提醒确认 ----
const showDelete = ref(false)
const deleteTarget = ref<CompanyInfo | null>(null)
const deleteStep = ref(1)
const deleteNameInput = ref('')
const deleting = ref(false)
const isDemoDelete = computed(() => Boolean(deleteTarget.value?.isDemo))
// 永久删除不可恢复：名称确认之外再加一道短信二次认证（action=delete_company）。
const boundPhone = computed(() => String(authStore.user?.phone || '').trim())
const deleteCode = ref('')
const deleteBizId = ref('')
const {
  loading: deleteSending,
  countdown: deleteCountdown,
  send: sendDeleteCodeRequest,
} = useVerificationCodeSender()

const deleteNameMatches = computed(
  () => (deleteTarget.value?.name || '').trim() === deleteNameInput.value.trim(),
)
const deleteStepUpReady = computed(
  () => Boolean(boundPhone.value && deleteCode.value.trim()),
)
const deleteTargetIsCurrent = computed(
  () => Boolean(deleteTarget.value && isCurrent(deleteTarget.value.company_id)),
)
const deleteFallbackCompany = computed(() => {
  if (!deleteTarget.value || !deleteTargetIsCurrent.value) return null
  return pickFallbackCompany(companies.value, deleteTarget.value.company_id, {
    includeDemo: !deleteTarget.value.isDemo,
  })
})

function deletePermission(co: CompanyInfo) {
  return canDeleteCompany(co, companies.value, authStore.currentCompanyId)
}

function openDelete(co: CompanyInfo) {
  const perm = deletePermission(co)
  if (!perm.allowed) {
    message.warning(perm.reason)
    return
  }
  deleteTarget.value = co
  deleteStep.value = 1
  deleteNameInput.value = ''
  deleteCode.value = ''
  deleteBizId.value = ''
  showDelete.value = true
}

async function sendDeleteCode() {
  const outcome = await sendDeleteCodeRequest(
    message,
    boundPhone.value,
    '当前账号尚未绑定手机号，请先前往个人设置绑定',
  )
  if (outcome.ok) deleteBizId.value = outcome.bizId
}

async function applyNextCompanySession(nextCompanyId: string, accessToken?: string | null) {
  if (accessToken) {
    authStore.setSession({
      access_token: accessToken,
      user_id: authStore.userId || authStore.user?.user_id || '',
      company_id: nextCompanyId,
    })
  } else {
    await authStore.switchCompanyContext(nextCompanyId)
  }
}

async function confirmDelete() {
  const target = deleteTarget.value
  if (!target) return
  if (!boundPhone.value) {
    message.warning('当前账号尚未绑定手机号，请先前往个人设置绑定')
    return
  }
  if (!deleteCode.value.trim()) {
    message.warning('请输入短信验证码完成安全验证')
    return
  }
  deleting.value = true
  try {
    const stepUp = await requestStepUp({
      action: 'delete_company',
      companyId: target.company_id,
      phone: boundPhone.value,
      code: deleteCode.value.trim(),
      bizId: deleteBizId.value || undefined,
    })
    const result = await apiDeleteCompany(
      target.company_id,
      deleteNameInput.value.trim(),
      stepUp.stepUpToken,
    )
    showDelete.value = false
    deleteTarget.value = null
    if (result?.nextCompanyId) {
      await applyNextCompanySession(result.nextCompanyId, result.accessToken)
      message.success(
        `主体「${target.name}」已永久删除，已切换至「${result.nextCompanyName || '其他账套'}」`,
      )
    } else {
      message.success(`主体「${target.name}」已永久删除`)
    }
    // 重新拉档案后必须回填页面本地列表：这里的 companies 是 fetchProfile 之前
    // 拷来的旧数组，不重取就还指着已删除的卡片，要整页刷新才消失。
    await authStore.fetchProfile()
    loadCompanies()
    void usageStore.ensureLoaded(true).catch(() => {})
    if (authStore.companies.length === 0) {
      message.info('当前已无主体，请新建一个主体后继续使用')
    }
  } catch (err) {
    reportErrorToast(message, err, '删除失败')
  } finally {
    deleting.value = false
  }
}

async function confirmDemoDelete() {
  const target = deleteTarget.value
  if (!target || deleting.value) return
  deleting.value = true
  try {
    const result = await deleteDemoCompany(target.company_id)
    guideStore.patch({ demoCompanyId: null })
    showDelete.value = false
    deleteTarget.value = null
    if (result.nextCompanyId) {
      await applyNextCompanySession(result.nextCompanyId, result.accessToken)
      message.success('演示账套已删除，已切换账套')
    } else {
      message.success(`演示账套「${target.name}」已删除`)
    }
    await authStore.fetchProfile()
    loadCompanies()
    void usageStore.ensureLoaded(true).catch(() => {})
  } catch (err) {
    reportErrorToast(message, err, '删除失败')
  } finally {
    deleting.value = false
  }
}

// ---- 财税机构托管（路径 B：老客户自助输入绑定码 / 查看或解绑） ----
const showFirmBinding = ref(false)
const firmBindingLoading = ref(false)
const firmBindingSubmitting = ref(false)
const firmBinding = ref<CompanyFirmBindingResponse | null>(null)
const firmBindCode = ref('')

const currentCompany = computed(
  () => companies.value.find((co) => isCurrent(co.company_id)) || null,
)
const canManageFirmBinding = computed(() =>
  Boolean(
    currentCompany.value &&
      !currentCompany.value.isDemo &&
      currentCompany.value.is_owner !== false &&
      normalizeRole(currentCompany.value.role) === 'owner',
  ),
)

async function loadCurrentFirmBinding(silent = false) {
  firmBindingLoading.value = true
  try {
    firmBinding.value = await getCurrentCompanyBinding()
  } catch (err) {
    firmBinding.value = null
    if (!silent) reportErrorToast(message, err, '获取托管状态失败')
  } finally {
    firmBindingLoading.value = false
  }
}

watch(
  () => authStore.currentCompanyId,
  (nextId) => {
    if (nextId) void loadCurrentFirmBinding(true)
    else firmBinding.value = null
  },
)

function openFirmBinding() {
  firmBindCode.value = ''
  showFirmBinding.value = true
  void loadCurrentFirmBinding()
}

async function handleBindFirm() {
  const code = firmBindCode.value.trim().toUpperCase()
  if (!code) {
    message.warning('请输入财税机构提供的绑定码')
    return
  }
  firmBindingSubmitting.value = true
  try {
    await bindCompanyToFirm({
      bindCode: code,
      companyId: authStore.currentCompanyId || undefined,
    })
    firmBindCode.value = ''
    message.success('已绑定财税机构，月结时可提交审核关账')
    await loadCurrentFirmBinding()
  } catch (err) {
    reportErrorToast(message, err, '绑定失败，请核对绑定码')
  } finally {
    firmBindingSubmitting.value = false
  }
}

async function handleUnbindFirm() {
  const companyId = authStore.currentCompanyId
  if (!companyId) return
  firmBindingSubmitting.value = true
  try {
    await unbindFirmClient(companyId, '老板自助解除托管')
    message.success('已解除财税机构托管，恢复自主关账')
    await loadCurrentFirmBinding()
  } catch (err) {
    reportErrorToast(message, err, '解除托管失败')
  } finally {
    firmBindingSubmitting.value = false
  }
}
</script>

<template>
  <div class="companies-page">
    <div class="page-header">
      <div>
        <h2>主体管理</h2>
        <p class="text-muted">
          管理您的所有公司及纳税人身份
          <template v-if="maxCompanies !== null">
            · 自建账套 {{ ownedCompaniesCount }} / {{ maxCompanies }} 个（受邀协作不占上限）
          </template>
        </p>
      </div>
      <NSpace>
        <NButton v-if="canManageFirmBinding" secondary @click="openFirmBinding">
          财税托管
        </NButton>
        <NButton type="primary" :disabled="companyLimitReached" @click="showCreate = true">
          新增主体
        </NButton>
      </NSpace>
    </div>

    <NAlert v-if="companyLimitReached" type="info" :bordered="false" style="margin-bottom: 16px">
      当前套餐最多支持 {{ maxCompanies }} 个账套；未来将面向代账机构开放更多账套方案。如需新建，请先清理闲置账套。
    </NAlert>

    <NSpace vertical :size="16">
      <NCard
        v-for="co in companies"
        :key="co.company_id"
        :bordered="true"
        :class="{ 'active-card': isCurrent(co.company_id) }"
        hoverable
        @click="handleSelect(co)"
      >
        <div class="company-card">
          <div class="card-actions" @click.stop>
            <NTooltip v-if="!co.isDemo && co.is_owner !== false && normalizeRole(co.role) === 'owner'" trigger="hover">
              <template #trigger>
                <span class="icon-wrap">
                  <NButton
                    quaternary
                    circle
                    size="small"
                    class="icon-action"
                    aria-label="编辑主体"
                    @click.stop="openEdit(co)"
                  >
                    <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                      <path d="M12 20h9" />
                      <path d="M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4Z" />
                    </svg>
                  </NButton>
                </span>
              </template>
              编辑主体
            </NTooltip>

            <NTooltip v-if="co.is_owner !== false && normalizeRole(co.role) === 'owner'" trigger="hover">
              <template #trigger>
                <span class="icon-wrap">
                  <NButton
                    quaternary
                    circle
                    size="small"
                    class="icon-action is-danger"
                    :disabled="!deletePermission(co).allowed"
                    aria-label="删除主体"
                    @click.stop="openDelete(co)"
                  >
                    <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                      <path d="M3 6h18" />
                      <path d="M8 6V4h8v2" />
                      <path d="M19 6l-1 14H6L5 6" />
                      <path d="M10 11v5M14 11v5" />
                    </svg>
                  </NButton>
                </span>
              </template>
              {{ deletePermission(co).allowed ? (co.isDemo ? '删除演示账套' : '删除主体') : deletePermission(co).reason }}
            </NTooltip>

            <NPopconfirm
              v-if="co.is_owner === false"
              positive-text="确认退出"
              negative-text="取消"
              @positive-click="handleLeaveCompany(co)"
            >
              <template #trigger>
                <NButton
                  quaternary
                  size="small"
                  type="error"
                  :loading="leavingCompanyId === co.company_id"
                  aria-label="退出协作"
                  @click.stop
                >
                  退出协作
                </NButton>
              </template>
              确定退出「{{ co.name }}」协作吗？退出后将立即失去该账套访问权，如需再次加入需由企业所有者重新邀请。
            </NPopconfirm>
          </div>

          <div class="card-main">
            <div class="info">
              <h3 class="company-name">{{ co.name }}</h3>
              <div class="tags">
                <NTag size="small" :type="ROLE_TAG_TYPES[normalizeRole(co.role)]" :bordered="false">
                  {{ ROLE_LABELS[normalizeRole(co.role)] }}
                </NTag>
                <NTag v-if="co.is_owner === false" size="small" :bordered="false">受邀协作</NTag>
                <NTag size="small" :bordered="false">{{ co.type || '有限责任公司' }}</NTag>
                <NTag v-if="co.industry" size="small" :bordered="false">{{ co.industry }}</NTag>
                <NTag size="small" type="info" :bordered="false">{{ co.taxpayerType || '小规模纳税人' }}</NTag>
                <NTag v-if="co.isDemo" size="small" type="warning" :bordered="false">演示账套</NTag>
                <NTag v-if="isCurrent(co.company_id)" size="small" type="success" :bordered="false">当前使用</NTag>
                <NTag
                  v-if="isCurrent(co.company_id) && firmBinding?.bound && firmBinding.firm"
                  size="small"
                  type="primary"
                  :bordered="false"
                >
                  财税托管 · {{ firmBinding.firm.name }}
                </NTag>
              </div>
            </div>
          </div>
          <div class="card-footer">
            <span class="date">启用日期：{{ co.startDate || '—' }}</span>
            <span v-if="co.incorporationDate" class="date">成立日期：{{ co.incorporationDate }}</span>
            <span
              v-if="isCurrent(co.company_id) && firmBinding?.bound && firmBinding.firm"
              class="date"
            >
              服务机构：{{ firmBinding.firm.name }}（负责会计：{{ firmBinding.binding?.assignedAccountantName || '待分配' }}）
            </span>
            <span v-if="co.isDemo" class="date">演示账套仅供体验，不可修改主体信息</span>
          </div>
        </div>
      </NCard>
    </NSpace>

    <SoloEmpty
      v-if="companies.length === 0"
      title="还没有主体"
      description="先建一个主体（公司 / 个体户），所有账都记在它名下。点右上角「新增主体」开始。"
      icon="ri-building-line"
      class="empty"
    />

    <!-- Delete Modal：演示账套单步确认 / 正式主体三步确认 -->
    <NModal
      v-model:show="showDelete"
      preset="card"
      :title="isDemoDelete ? '删除演示账套' : '删除主体'"
      style="width: 560px; max-width: 92vw;"
      :mask-closable="false"
    >
      <div v-if="deleteTarget" class="delete-body">
        <template v-if="isDemoDelete">
          <p class="delete-warning">
            即将删除演示账套「{{ deleteTarget.name }}」，其中的演示样本数据会被全部清空。
          </p>
          <p v-if="deleteTargetIsCurrent && deleteFallbackCompany" class="delete-switch-note">
            当前正在使用此演示账套，删除后将自动切换至「{{ deleteFallbackCompany.name }}」。
          </p>
          <p v-else-if="deleteTargetIsCurrent" class="delete-switch-note">
            当前仅此一本演示账套，删除后将自动为您创建一本空白正式账套。
          </p>
          <p class="delete-demo-note">
            不影响您的真实账套，后续可在「上手引导」随时重新生成。
          </p>
        </template>

        <template v-else>
          <div class="delete-steps">
            <span :class="{ active: deleteStep >= 1 }">1 风险确认</span>
            <span :class="{ active: deleteStep >= 2 }">2 输入名称</span>
            <span :class="{ active: deleteStep >= 3 }">3 最终确认</span>
          </div>

          <template v-if="deleteStep === 1">
            <p class="delete-warning">
              即将永久删除主体「{{ deleteTarget.name }}」，以下数据会一并删除，且<strong>无法恢复</strong>：
            </p>
            <p v-if="deleteTargetIsCurrent && deleteFallbackCompany" class="delete-switch-note">
              当前正在使用此主体，删除后将自动切换至「{{ deleteFallbackCompany.name }}」。
            </p>
            <ul class="delete-list">
              <li>全部账目、凭证、期初余额与财务报表</li>
              <li>银行流水、发票、工资社保、固定资产与折旧</li>
              <li>税务作业包、征期记录、待办与 AI 草稿</li>
              <li>公司画像、成员关系、MCP 访问令牌与调用日志</li>
            </ul>
          </template>

          <template v-else-if="deleteStep === 2">
            <p class="delete-warning">请输入主体名称以确认删除：</p>
            <p class="delete-name-hint">{{ deleteTarget.name }}</p>
            <NInput v-model:value="deleteNameInput" placeholder="请输入完整主体名称" />
          </template>

          <template v-else>
            <p class="delete-final">
              最后确认：主体「{{ deleteTarget.name }}」删除后不可恢复，确定继续吗？
            </p>
            <p v-if="deleteTargetIsCurrent && deleteFallbackCompany" class="delete-switch-note">
              当前正在使用此主体，删除后将自动切换至「{{ deleteFallbackCompany.name }}」。
            </p>
            <div class="delete-stepup">
              <p class="delete-warning">短信二次验证（验证码发送至账号绑定手机号）</p>
              <NSpace vertical :size="12">
                <div v-if="boundPhone" class="bound-phone-pill">
                  <i class="ri-smartphone-line" aria-hidden="true" />
                  <span class="bound-phone-num">{{ maskPhone(boundPhone) }}</span>
                  <span class="bound-phone-tag">当前账号自动带入</span>
                </div>
                <div v-else class="bound-phone-missing">
                  当前账号尚未绑定手机号，请先前往「我的」绑定手机号后再操作。
                </div>
                <NSpace>
                  <NInput
                    v-model:value="deleteCode"
                    placeholder="6 位短信验证码"
                    :maxlength="6"
                    :disabled="deleting || !boundPhone"
                  />
                  <NButton
                    :loading="deleteSending"
                    :disabled="deleteSending || deleteCountdown > 0 || deleting || !boundPhone"
                    @click="sendDeleteCode"
                  >
                    {{ deleteCountdown > 0 ? `${deleteCountdown}s 后重发` : '发送验证码' }}
                  </NButton>
                </NSpace>
              </NSpace>
            </div>
          </template>
        </template>
      </div>
      <template #footer>
        <NSpace v-if="isDemoDelete" justify="end">
          <NButton :disabled="deleting" @click="showDelete = false">取消</NButton>
          <NButton type="error" :loading="deleting" @click="confirmDemoDelete">
            确认删除
          </NButton>
        </NSpace>
        <NSpace v-else justify="end">
          <NButton @click="showDelete = false">取消</NButton>
          <NButton v-if="deleteStep > 1" @click="deleteStep -= 1">上一步</NButton>
          <NButton v-if="deleteStep === 1" type="error" @click="deleteStep = 2">继续</NButton>
          <NButton
            v-else-if="deleteStep === 2"
            type="error"
            :disabled="!deleteNameMatches"
            @click="deleteStep = 3"
          >
            下一步
          </NButton>
          <NButton
            v-else
            type="error"
            :loading="deleting"
            :disabled="!deleteStepUpReady"
            @click="confirmDelete"
          >
            永久删除
          </NButton>
        </NSpace>
      </template>
    </NModal>

    <!-- Create Modal -->
    <NModal
      v-model:show="showCreate"
      :title="createSuccessState ? '主体创建成功' : '新增主体'"
      preset="card"
      style="width: 720px; max-width: 92vw;"
      :mask-closable="!creating"
    >
      <!-- 若刚刚创建成功，展示清晰的下一步行动卡 -->
      <div v-if="createSuccessState" class="create-success-panel">
        <div class="create-success-header">
          <i class="ri-checkbox-circle-fill success-icon" aria-hidden="true" />
          <div class="success-header-text">
            <h3>「{{ createSuccessState.name }}」已创建完成</h3>
            <p>
              {{ createSuccessSwitchNotice(createSuccessState.switched, createSuccessState.prevCompanyName) }}
              每一步明确推进，为你规划接下来的推荐操作：
            </p>
          </div>
        </div>

        <p v-if="createSuccessState.startDate" class="create-success-start">
          记账起始月：{{ formatStartMonth(createSuccessState.startDate) }}
        </p>

        <div class="next-step-cards">
          <!-- 从零建账：主推开始首月记账，税费种认定放报税前核对 -->
          <template v-if="createSuccessState.onboardingType === 'new'">
            <div class="next-step-card primary-card" role="button" tabindex="0" @click="handleNextAction('/closing-wizard?step=1')">
              <div class="step-card-badge">推荐第一步</div>
              <div class="step-card-content">
                <i class="ri-file-upload-line step-icon" aria-hidden="true" />
                <div class="step-text">
                  <strong>开始首月记账（上传流水与发票）</strong>
                  <span>导入第一个月的银行流水和发票，系统自动生成账目、利润与现金流报表</span>
                </div>
              </div>
              <NButton type="primary" size="small">开始首月记账</NButton>
            </div>

            <div class="next-step-card secondary-card" role="button" tabindex="0" @click="handleNextAction('/tax-registration')">
              <div class="step-card-content">
                <i class="ri-government-line step-icon" aria-hidden="true" />
                <div class="step-text">
                  <strong>同步电子税务局税费种认定（报税前完成即可）</strong>
                  <span>日常记账可先跳过；正式报税前花 1 分钟同步税局认定表，对齐各地附加税率与征期</span>
                </div>
              </div>
              <NButton secondary size="small">去税费种认定</NButton>
            </div>
          </template>

          <!-- 已记账公司（代账转入）：主推导入期初，备选税费种认定 -->
          <template v-else>
            <div class="next-step-card primary-card" role="button" tabindex="0" @click="handleNextAction('/mine/opening')">
              <div class="step-card-badge">推荐第一步</div>
              <div class="step-card-content">
                <i class="ri-exchange-box-line step-icon" aria-hidden="true" />
                <div class="step-text">
                  <strong>导入期初科目余额表</strong>
                  <span>上传上一家代账软件导出的科目余额表 Excel，保证新老账目无缝衔接</span>
                </div>
              </div>
              <NButton type="primary" size="small">去导入期初余额</NButton>
            </div>

            <div class="next-step-card secondary-card" role="button" tabindex="0" @click="handleNextAction('/tax-registration')">
              <div class="step-card-content">
                <i class="ri-government-line step-icon" aria-hidden="true" />
                <div class="step-text">
                  <strong>同步税费种认定</strong>
                  <span>对照税局核定的税种、税率与月/季周期，避免报税漏项或算错附加税</span>
                </div>
              </div>
              <NButton secondary size="small">去税费种认定</NButton>
            </div>
          </template>
        </div>
      </div>

      <template v-else>
        <NForm class="create-form">
          <!-- 营业执照识别：只做预填。取消上传或识别失败都不影响手填，照片不落库 -->
          <div class="license-ocr">
            <button
              type="button"
              class="license-ocr-drop"
              :class="{ 'is-busy': licenseBusy }"
              :disabled="creating || licenseBusy"
              @click="pickLicenseFile"
              @dragover.prevent
              @drop.prevent="onLicenseDrop"
            >
              <span class="license-ocr-icon" aria-hidden="true">
                <i :class="licenseBusy ? 'ri-loader-4-line is-spinning' : 'ri-scan-2-line'" />
              </span>
              <span class="license-ocr-copy">
                <strong>{{ licenseBusy ? '正在识别营业执照…' : '上传营业执照，自动填写' }}</strong>
                <span>{{
                  licenseBusy
                    ? '通常几秒完成，识别结果会先请你核对'
                    : '照片或截图均可，仅用于本次识别，不会保存'
                }}</span>
              </span>
              <span class="license-ocr-action" aria-hidden="true">
                {{ licenseBusy ? '识别中' : '选择图片' }}
              </span>
            </button>
            <input
              ref="licenseInput"
              class="license-ocr-input"
              type="file"
              accept="image/png,image/jpeg,image/bmp"
              @change="onLicensePicked"
            />
            <div v-if="licenseError" class="license-ocr-status is-error" role="status">
              <p class="license-ocr-status-line">
                <i class="ri-error-warning-line" aria-hidden="true" />
                <span>{{ licenseError }}</span>
              </p>
            </div>
            <div
              v-else-if="licenseResult"
              class="license-ocr-status"
              :class="`is-${licenseResult.tone}`"
              role="status"
            >
              <p class="license-ocr-status-line">
                <i
                  :class="licenseResult.tone === 'success' ? 'ri-checkbox-circle-fill' : 'ri-information-line'"
                  aria-hidden="true"
                />
                <span v-if="licenseResult.filled.length">
                  已填入 {{ licenseResult.filled.length }} 项：{{ licenseResult.filled.join(' · ') }}
                </span>
                <span v-else>没有空字段可填，你已填的内容保持不动</span>
              </p>
              <p v-if="licenseResult.kept.length" class="license-ocr-status-line is-muted">
                <i class="ri-shield-check-line" aria-hidden="true" />
                <span>保留了你已填的 {{ licenseResult.kept.length }} 项：{{ licenseResult.kept.join(' · ') }}</span>
              </p>
              <ul v-if="licenseResult.notices.length" class="license-ocr-notes">
                <li v-for="note in licenseResult.notices" :key="note">{{ note }}</li>
              </ul>
            </div>
          </div>
          <NGrid :cols="2" :x-gap="16" :y-gap="8">
            <NGi :span="2">
              <div class="form-section-title">第一步：主体信息</div>
            </NGi>

            <NGi>
              <NFormItem label="公司名称" required>
                <NInput
                  :value="createForm.name"
                  placeholder="请输入公司全称"
                  @update:value="onCreateNameChange"
                />
              </NFormItem>
            </NGi>
            <NGi>
              <!-- 税号是申报作业包和报表报送的必填项，建账时即要求填写 -->
              <NFormItem label="纳税人识别号" required>
                <div class="tax-id-stack">
                  <NInput
                    v-model:value="createForm.taxId"
                    maxlength="20"
                    placeholder="15/17/18/20 位统一社会信用代码"
                  >
                    <template #suffix>
                      <NTooltip trigger="hover">
                        <template #trigger>
                          <NButton
                            text
                            tag="a"
                            class="tax-search-btn"
                            :class="{ 'is-ready': Boolean(createForm.name.trim()) }"
                            :href="bingSearchUrl(createForm.name)"
                            target="_blank"
                            :disabled="!createForm.name.trim()"
                            tabindex="-1"
                          >
                            查税号
                            <i class="ri-external-link-line" aria-hidden="true" />
                          </NButton>
                        </template>
                        {{ createForm.name.trim() ? '去必应/企查查搜索并复制统一社会信用代码' : '先填写左侧公司名称，即可一键搜索税号' }}
                      </NTooltip>
                    </template>
                  </NInput>
                  <div class="form-tip tax-id-tip">
                    没记住税号？传上方营业执照自动填，或输完公司名点「查税号」复制。
                  </div>
                </div>
              </NFormItem>
            </NGi>
            <NGi>
              <NFormItem label="主体类型">
                <div class="entity-type-stack">
                  <NSelect
                    :value="createForm.type"
                    :options="companyTypes"
                    @update:value="onCreateTypeChange"
                  />
                  <div v-if="entityTypeAutoHint" class="form-tip">
                    <i class="ri-information-line" aria-hidden="true" />
                    已根据公司名称自动匹配，可手动调整。
                  </div>
                  <div v-if="createForm.type !== '有限责任公司'" class="entity-type-hint">
                    该主体不缴企业所得税，按经营所得缴纳个人所得税（5%–35%）；税务申报模块的企业所得税作业包不适用，仅支持<strong>查账征收</strong>。
                  </div>
                  <div v-if="createForm.type !== '有限责任公司'" class="entity-type-hint">
                    <NCheckbox v-model:checked="createForm.auditCollectionConfirmed">
                      已确认本主体为查账征收（非定期定额 / 核定征收）
                    </NCheckbox>
                    <div style="margin-top: 2px; opacity: 0.85">
                      可在电子税务局 →「税费种认定」查看征收方式；核定征收暂不适用本系统。
                    </div>
                  </div>
                </div>
              </NFormItem>
            </NGi>
            <NGi>
              <NFormItem label="注册地" required>
                <NSelect
                  :key="`create-region-${regionSelectSync}`"
                  v-model:value="createForm.region"
                  :options="regionOptions"
                  filterable
                  placeholder="选择公司注册所在省市"
                />
              </NFormItem>
            </NGi>
            <NGi :span="2">
              <NFormItem>
                <template #label>
                  所属行业（选填）
                  <NPopover trigger="click" :style="{ maxWidth: '320px' }">
                    <template #trigger>
                      <i class="ri-question-line form-help-icon" />
                    </template>
                    <div>
                      可到爱企查、企查查等平台查询贵公司的所属行业（按国民经济行业分类的大类显示），照抄选择即可。
                      <NButton
                        size="tiny"
                        type="primary"
                        secondary
                        tag="a"
                        :href="bingSearchUrl(createForm.name)"
                        target="_blank"
                        :disabled="!createForm.name.trim()"
                        style="margin-top: 8px"
                      >
                        <i class="ri-external-link-line" />&nbsp;去搜索公司行业
                      </NButton>
                    </div>
                  </NPopover>
                </template>
                <div class="industry-field">
                  <!-- :key 哨兵计数器强制重渲染：见 onIndustryChange 注释 -->
                  <NSelect
                    :key="`create-${industrySelectSync}`"
                    v-model:value="createForm.industryCode"
                    :options="createIndustryOptions"
                    :loading="industryLoading"
                    :disabled="industryLoading"
                    placeholder="选填；可输入搜索"
                    clearable
                    filterable
                    :virtual-scroll="false"
                    @update:value="onIndustryChange('create', $event)"
                  />
                  <NButton text type="primary" size="tiny" class="industry-more-toggle" @click="showAllIndustries = !showAllIndustries">
                    {{ showAllIndustries ? '收起全部行业' : '找不到你的行业？显示全部行业' }}
                  </NButton>
                  <div
                    v-if="createForm.restrictedIndustry === 'yes'"
                    class="industry-restriction-hint is-restricted"
                  >
                    <div>该行业默认按「属于国家限制或禁止行业」处理，不享受小型微利企业优惠。</div>
                    <NButton
                      text
                      type="primary"
                      size="tiny"
                      class="industry-override-link"
                      @click="createForm.restrictedIndustry = 'no'"
                    >
                      实际不涉及限制类业务？改为「否」
                    </NButton>
                  </div>
                  <div
                    v-else-if="createForm.industryCode && defaultRestrictedFor('create') === 'yes'"
                    class="industry-restriction-hint"
                  >
                    <div>已按实际业务标记为「非限制/禁止行业」。</div>
                    <NButton
                      text
                      type="primary"
                      size="tiny"
                      class="industry-override-link"
                      @click="restoreIndustryDefault('create')"
                    >
                      恢复默认判断
                    </NButton>
                  </div>
                </div>
              </NFormItem>
            </NGi>

            <NGi :span="2">
              <div class="form-section-title">第二步：记账起点</div>
            </NGi>

            <NGi :span="2">
              <NFormItem label="建账情况">
                <!-- 只有两个场景，直接平铺成卡片：少一次展开，也把两条路的差别写在同一屏 -->
                <div class="onboarding-block">
                  <div class="onboarding-choice" role="radiogroup" aria-label="建账情况">
                    <button
                      type="button"
                      role="radio"
                      class="onboarding-option"
                      :class="{ active: createForm.onboardingType === 'new' }"
                      :aria-checked="createForm.onboardingType === 'new'"
                      @click="selectOnboardingType('new')"
                    >
                      <i class="ri-seedling-line" aria-hidden="true" />
                      <span class="onboarding-copy">
                        <strong>从零开始记账</strong>
                        <span>刚注册或以前没记过账，直接从所选月份开始记</span>
                      </span>
                      <i class="ri-checkbox-circle-fill onboarding-check" aria-hidden="true" />
                    </button>
                    <button
                      type="button"
                      role="radio"
                      class="onboarding-option"
                      :class="{ active: createForm.onboardingType === 'migration' }"
                      :aria-checked="createForm.onboardingType === 'migration'"
                      @click="selectOnboardingType('migration')"
                    >
                      <i class="ri-exchange-box-line" aria-hidden="true" />
                      <span class="onboarding-copy">
                        <strong>接续旧账</strong>
                        <span>以前找代账或软件记过账，创建后导入上月末科目余额表</span>
                      </span>
                      <i class="ri-checkbox-circle-fill onboarding-check" aria-hidden="true" />
                    </button>
                  </div>
                  <div class="form-tip onboarding-scope-tip">
                    <i class="ri-information-line" aria-hidden="true" />
                    按“是否已有账”选择，与公司成立多久无关；创建后未记账前仍可修改。
                  </div>
                </div>
              </NFormItem>
            </NGi>

            <NGi :span="1">
              <NFormItem required>
                <template #label>
                  开始记账月份
                  <NPopover trigger="click" :style="{ maxWidth: '360px' }">
                    <template #trigger>
                      <i class="ri-question-line form-help-icon" />
                    </template>
                    账套从这个月起记账。这个月之前的业务不会自动进账；有旧账请选「接续旧账」，或创建后用期初余额带入。公司成立早但以前没记过账，也选实际开始记账的月份，不要选成立月。
                  </NPopover>
                </template>
                <BookStartMonthField
                  v-model:start-date="createForm.startDate"
                  :onboarding-type="createForm.onboardingType"
                  :incorporation-date="createForm.incorporationDate"
                  size="large"
                />
              </NFormItem>
            </NGi>

            <NGi :span="1">
              <NFormItem>
                <template #label>
                  公司成立日期（选填）
                  <NPopover trigger="click" :style="{ maxWidth: '360px' }">
                    <template #trigger>
                      <i class="ri-question-line form-help-icon" />
                    </template>
                    营业执照上的成立日期。成立早于开始记账月份的（如 3 月成立、6 月才建账），填了才能把成立至开始记账前一月的损益累计带入期初；不填则按开始记账月份处理。它不会改变开始记账月份。
                  </NPopover>
                </template>
                <NDatePicker
                  :formatted-value="createForm.incorporationDate"
                  value-format="yyyy-MM-dd"
                  type="date"
                  fast-month-select
                  clearable
                  style="width: 100%"
                  placeholder="选择公司成立日期（选填）"
                  :is-date-disabled="(ts: number) => ts > Date.now()"
                  @update:formatted-value="onIncorporationDateChange"
                />
              </NFormItem>
            </NGi>
            <NGi v-if="showAcquisitionQuestion" :span="2">
              <div class="acquisition-row">
                <div class="acquisition-header">
                  <span class="acquisition-title">
                    {{ ACQUISITION_SOURCE_QUESTION }}
                    <span class="acquisition-optional">选填</span>
                  </span>
                  <button
                    type="button"
                    class="acquisition-skip"
                    @click="skipAcquisitionQuestion"
                  >
                    跳过
                  </button>
                </div>
                <div
                  class="acquisition-tags"
                  role="radiogroup"
                  :aria-label="ACQUISITION_SOURCE_QUESTION"
                >
                  <button
                    v-for="opt in ACQUISITION_SOURCE_OPTIONS"
                    :key="opt.value"
                    type="button"
                    role="radio"
                    class="acquisition-tag"
                    :class="{ active: selectedAcquisitionSource === opt.value }"
                    :aria-checked="selectedAcquisitionSource === opt.value"
                    @click="toggleAcquisitionSource(opt.value)"
                  >
                    {{ opt.label }}
                  </button>
                </div>
              </div>
            </NGi>
          </NGrid>
      </NForm>
      <div class="create-bottom-notes">
        <div class="form-tip"><i class="ri-information-line" />目前仅支持小规模纳税人，一般纳税人暂不支持</div>
        <div class="create-trust-bar">
          <i class="ri-shield-check-line" aria-hidden="true" />
          <span>基础版免费可用（最多 3 套账）· AI 不用数据训练 · 凭证报表随时导出</span>
          <button type="button" class="create-trust-link" @click="openPricingSecurityFromCreate">
            费用与安全说明
          </button>
        </div>
      </div>
      </template>
      <template #footer>
        <div v-if="createSuccessState" class="success-modal-footer">
          <NButton @click="closeSuccessModal">稍后处理，留在本页</NButton>
        </div>
        <NSpace v-else justify="end">
          <NButton @click="showCreate = false">取消</NButton>
          <NButton
            type="primary"
            :loading="creating"
            :disabled="createForm.type !== '有限责任公司' && !createForm.auditCollectionConfirmed"
            @click="handleCreate"
          >确认创建</NButton>
        </NSpace>
      </template>
    </NModal>

    <!-- Edit Modal -->
    <NModal v-model:show="showEdit" title="编辑主体" preset="card" style="width: 720px; max-width: 92vw;">
      <NForm>
        <NGrid :cols="2" :x-gap="16">
          <NGi>
            <NFormItem label="名称" required>
              <NInput v-model:value="editForm.name" placeholder="账本或公司全称" />
            </NFormItem>
          </NGi>
          <NGi>
            <NFormItem label="纳税人识别号" required>
              <NInput v-model:value="editForm.taxId" maxlength="20" placeholder="15/17/18/20 位字母数字">
                <template #suffix>
                  <NTooltip trigger="hover">
                    <template #trigger>
                      <NButton
                        text
                        tag="a"
                        class="tax-search-btn"
                        :class="{ 'is-ready': Boolean(editForm.name.trim()) }"
                        :href="bingSearchUrl(editForm.name)"
                        target="_blank"
                        :disabled="!editForm.name.trim()"
                        tabindex="-1"
                      >
                        查税号
                        <i class="ri-external-link-line" aria-hidden="true" />
                      </NButton>
                    </template>
                    {{ editForm.name.trim() ? '去必应/企查查搜索并复制统一社会信用代码' : '先填写公司名称，即可一键搜索税号' }}
                  </NTooltip>
                </template>
              </NInput>
            </NFormItem>
          </NGi>
          <NGi>
            <NFormItem label="主体类型">
              <div class="entity-type-stack">
                <NSelect
                  v-model:value="editForm.type"
                  :options="companyTypes"
                  @update:value="() => { editForm.auditCollectionConfirmed = false }"
                />
                <div v-if="editForm.type !== '有限责任公司'" class="entity-type-hint">
                  该主体不缴企业所得税，按经营所得缴纳个人所得税（5%–35%）；企业所得税作业包不适用，
                  经营所得 A 表预缴与 B 表汇算作业包见税务申报页。
                </div>
                <div v-if="editForm.type !== '有限责任公司'" class="entity-type-hint">
                  <NCheckbox v-model:checked="editForm.auditCollectionConfirmed">
                    已确认本主体为查账征收（非定期定额 / 核定征收）
                  </NCheckbox>
                  <div style="margin-top: 2px; opacity: 0.85">
                    可在电子税务局 →「税费种认定」查看征收方式；核定征收暂不适用本系统。
                  </div>
                </div>
                <div
                  v-if="editForm.type !== '有限责任公司' && !iitCycleSynced"
                  class="entity-type-hint iit-cycle-field"
                >
                  <span>经营所得税预缴周期（按税局核定，缺省季报）</span>
                  <NSelect
                    v-model:value="editForm.businessIncomeIitFilingCycle"
                    size="small"
                    clearable
                    style="max-width: 160px"
                    :options="[
                      { label: '季报', value: 'quarter' },
                      { label: '月报', value: 'month' },
                    ]"
                    placeholder="季报（缺省）"
                  />
                </div>
              </div>
            </NFormItem>
          </NGi>
          <!-- 认定表已接管时整格隐去（v-if 必须在 NGi 上：留在 NFormItem 会空出一个格子），
               周期去税费种认定页看/改，这里不重复解释 -->
          <NGi v-if="!vatCycleSynced">
            <NFormItem label="增值税申报周期">
              <div class="entity-type-stack">
                <NSelect
                  v-model:value="editForm.vatFilingCycle"
                  :options="[
                    { label: '季报（季销售额 30 万以下免征）', value: 'quarter' },
                    { label: '月报（月销售额 10 万以下免征）', value: 'month' },
                  ]"
                  placeholder="季报（缺省）"
                />
                <div class="entity-type-hint">
                  按主管税务机关核定的纳税期限填写。小规模纳税人可选月报或季报，
                  <strong>一经选择，一个会计年度内不得变更</strong>；免税额度随周期变化，
                  选错会直接影响增值税计算与申报。
                </div>
              </div>
            </NFormItem>
          </NGi>
          <NGi>
            <NFormItem label="注册地">
              <NSelect
                v-model:value="editForm.region"
                :options="regionOptions"
                filterable
                clearable
                placeholder="选择公司注册所在省市"
              />
            </NFormItem>
          </NGi>
          <NGi>
            <NFormItem>
              <template #label>
                公司成立日期（选填）
                <NPopover trigger="click" :style="{ maxWidth: '320px' }">
                  <template #trigger>
                    <i class="ri-question-line form-help-icon" />
                  </template>
                  营业执照上的成立日期。成立早于账套启用的（如 3 月成立、6 月才建账），填了才能把成立至启用前一月的损益累计带入期初；不填则按启用日期处理。
                </NPopover>
              </template>
              <NDatePicker
                v-model:formatted-value="editForm.incorporationDate"
                value-format="yyyy-MM-dd"
                type="date"
                fast-month-select
                clearable
                style="width: 100%"
                placeholder="选择公司成立日期（选填）"
                :is-date-disabled="(ts: number) => ts > Date.now()"
              />
            </NFormItem>
          </NGi>
          <NGi>
            <NFormItem required>
              <template #label>
                启用日期
                <NPopover trigger="click" :style="{ maxWidth: '320px' }">
                  <template #trigger>
                    <i class="ri-question-line form-help-icon" />
                  </template>
                  账套从此日开始记账。从代账或手工账转来的，填接账后账套启用的起始日即可；更早的业务请在「我的 → 期初设置」中以期初余额带入。
                </NPopover>
              </template>
              <NDatePicker
                v-model:formatted-value="editForm.startDate"
                value-format="yyyy-MM-dd"
                type="date"
                fast-month-select
                clearable
                style="width: 100%"
                placeholder="选择账套启用日期"
                :is-date-disabled="(ts: number) => ts > Date.now()"
              />
            </NFormItem>
          </NGi>
          <NGi :span="2">
            <NFormItem>
              <template #label>
                所属行业
                <NPopover trigger="click" :style="{ maxWidth: '320px' }">
                  <template #trigger>
                    <i class="ri-question-line form-help-icon" />
                  </template>
                  <div>
                    可到爱企查、企查查等平台查询贵公司的所属行业（按国民经济行业分类的大类显示），照抄选择即可。
                    <NButton
                      size="tiny"
                      type="primary"
                      secondary
                      tag="a"
                      :href="bingSearchUrl(editForm.name)"
                      target="_blank"
                      :disabled="!editForm.name.trim()"
                      style="margin-top: 8px"
                    >
                      <i class="ri-external-link-line" />&nbsp;去搜索公司行业
                    </NButton>
                  </div>
                </NPopover>
              </template>
              <div class="industry-field">
                <!-- :key 哨兵计数器强制重渲染：见 onIndustryChange 注释 -->
                <NSelect
                  :key="`edit-${industrySelectSync}`"
                  v-model:value="editForm.industryCode"
                  :options="editIndustryOptions"
                  :loading="industryLoading"
                  :disabled="industryLoading"
                  placeholder="选填；可输入搜索"
                  clearable
                  filterable
                  :virtual-scroll="false"
                  @update:value="onIndustryChange('edit', $event)"
                />
                <NButton text type="primary" size="tiny" class="industry-more-toggle" @click="showAllIndustries = !showAllIndustries">
                  {{ showAllIndustries ? '收起全部行业' : '找不到你的行业？显示全部行业' }}
                </NButton>
                <div
                  v-if="editForm.legacyIndustryName && !editForm.industryCode"
                  class="industry-restriction-hint"
                >
                  当前主体沿用历史行业「{{ editForm.legacyIndustryName }}」。不改行业时会原样保留；重新选择后将关联后台模板。
                </div>
                <div
                  v-if="editForm.restrictedIndustry === 'yes'"
                  class="industry-restriction-hint is-restricted"
                >
                  <div>该行业默认按「属于国家限制或禁止行业」处理，不享受小型微利企业优惠。</div>
                  <NButton
                    text
                    type="primary"
                    size="tiny"
                    class="industry-override-link"
                    @click="editForm.restrictedIndustry = 'no'"
                  >
                    实际不涉及限制类业务？改为「否」
                  </NButton>
                </div>
                <div
                  v-else-if="editForm.industryCode && defaultRestrictedFor('edit') === 'yes'"
                  class="industry-restriction-hint"
                >
                  <div>已按实际业务标记为「非限制/禁止行业」。</div>
                  <NButton
                    text
                    type="primary"
                    size="tiny"
                    class="industry-override-link"
                    @click="restoreIndustryDefault('edit')"
                  >
                    恢复默认判断
                  </NButton>
                </div>
              </div>
            </NFormItem>
          </NGi>
          <NGi :span="2">
            <NFormItem label="建账方式">
              <div class="entity-type-stack">
                <NSelect
                  v-model:value="editForm.onboardingType"
                  :options="[
                    { label: '新成立公司从零记账（无历史期初余额）', value: 'new' },
                    { label: '从其他代账/软件转入（需先完成期初建账）', value: 'migration' },
                  ]"
                />
                <div class="entity-type-hint">
                  未产生业务凭证前可调整；从其他代账转入需先完成期初建账。
                </div>
              </div>
            </NFormItem>
          </NGi>
        </NGrid>
      </NForm>
      <div class="form-tip"><i class="ri-information-line" />目前仅支持小规模纳税人，一般纳税人暂不支持</div>
      <template #footer>
        <NSpace justify="end">
          <NButton @click="showEdit = false">取消</NButton>
          <NButton type="primary" :loading="saving" @click="handleSaveEdit">保存</NButton>
        </NSpace>
      </template>
    </NModal>

    <!-- 财税机构托管弹窗（路径 B） -->
    <NModal
      v-model:show="showFirmBinding"
      preset="card"
      title="财税托管"
      style="width: 500px; max-width: 92vw;"
    >
      <div v-if="firmBindingLoading" class="text-muted" style="padding: 12px 0;">
        正在加载托管状态…
      </div>
      <template v-else-if="firmBinding?.bound && firmBinding.firm">
        <NAlert type="success" :bordered="false" style="margin-bottom: 14px;">
          当前主体「{{ currentCompany?.name }}」已托管至财税机构
        </NAlert>
        <NSpace vertical :size="8" style="font-size: 13.5px;">
          <div><strong>合作机构：</strong>{{ firmBinding.firm.name }}</div>
          <div>
            <strong>负责会计：</strong>
            {{ firmBinding.binding?.assignedAccountantName || '暂未分配（由机构管理员统筹）' }}
          </div>
          <div class="text-muted">
            绑定后，您可继续日常记账；月底结账时提交给会计审核并由对方完成关账。解除托管后将立即恢复自主关账。
          </div>
        </NSpace>
      </template>
      <template v-else>
        <p class="text-muted" style="margin: 0 0 14px; line-height: 1.6;">
          如果您已与合作财税工作室签约，输入对方提供的机构绑定码，即可将当前主体「{{ currentCompany?.name }}」托管给财税机构进行月结审核关账。未绑定时可完全自主记账关账。
        </p>
        <NFormItem label="机构绑定码">
          <NInput
            v-model:value="firmBindCode"
            placeholder="请输入财税机构提供的绑定码"
            :disabled="firmBindingSubmitting"
            @keyup.enter="handleBindFirm"
          />
        </NFormItem>
        <p class="legal-consent-note">
          确认绑定即授权该财税机构主管及指派会计读写本企业账套并执行月结复核，您可随时解除托管。详见
          <a href="/agreement" target="_blank" rel="noreferrer">《服务协议》</a>
          与
          <a href="/privacy" target="_blank" rel="noreferrer">《隐私政策》</a>。
        </p>
      </template>
      <template #footer>
        <NSpace justify="end">
          <NButton @click="showFirmBinding = false">关闭</NButton>
          <NPopconfirm
            v-if="firmBinding?.bound"
            positive-text="确认解除"
            negative-text="取消"
            @positive-click="handleUnbindFirm"
          >
            <template #trigger>
              <NButton type="error" secondary :loading="firmBindingSubmitting">
                解除托管
              </NButton>
            </template>
            确定解除与「{{ firmBinding?.firm?.name }}」的托管关系吗？解除后机构会计将无法再访问本账套，您将恢复自主关账。
          </NPopconfirm>
          <NButton
            v-else-if="!firmBindingLoading"
            type="primary"
            :loading="firmBindingSubmitting"
            @click="handleBindFirm"
          >
            确认绑定
          </NButton>
        </NSpace>
      </template>
    </NModal>
  </div>
</template>

<style scoped>
.companies-page {
  max-width: var(--page-width-narrow);
  margin: 0 auto;
}
.form-tip {
  display: flex;
  align-items: center;
  gap: 4px;
  font-size: 12.5px;
  color: var(--solo-text-muted);
  margin-top: 4px;
}
.create-bottom-notes {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.create-trust-bar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  padding: 8px 10px;
  border-radius: var(--solo-radius-control, 8px);
  background: var(--solo-bg-soft);
  border: 1px solid var(--solo-border-light);
  font-size: 12px;
  color: var(--solo-text-secondary);
}
.create-trust-bar i {
  color: var(--solo-income, #0f7354);
  font-size: 14px;
  flex-shrink: 0;
}
.create-trust-link {
  margin-left: auto;
  padding: 0;
  border: none;
  background: transparent;
  font: inherit;
  font-weight: 500;
  color: var(--solo-primary);
  cursor: pointer;
}
.create-trust-link:hover {
  text-decoration: underline;
}
/* NFormItem 总会预留一行反馈区；没有校验提示时这 24px 是纯空白。 */
.create-form :deep(.n-form-item-feedback-wrapper:empty) {
  display: none;
}
.onboarding-scope-tip {
  margin-top: 8px;
}
/* NFormItem 的 blank 是 row flex：卡片与说明必须同包一层，说明才会落在卡片下方 */
.onboarding-block {
  width: 100%;
}
.form-section-title {
  display: flex;
  align-items: center;
  gap: 6px;
  margin: 12px 0 2px;
  font-size: 13px;
  font-weight: 600;
  color: var(--solo-text-secondary);
}
.form-section-title::before {
  content: '';
  width: 3px;
  height: 12px;
  border-radius: 2px;
  background: var(--solo-primary);
}
.form-help-icon {
  cursor: pointer;
  margin-left: 4px;
  font-size: 14px;
  color: var(--solo-text-muted);
}
.tax-id-stack {
  display: flex;
  flex-direction: column;
  width: 100%;
}
.tax-id-tip {
  margin-top: 4px;
  font-size: 12px;
  line-height: 1.45;
}
.tax-search-btn {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  padding-left: 6px;
  font-size: 12.5px;
  font-weight: 500;
  color: var(--solo-text-muted);
  white-space: nowrap;
}
.tax-search-btn.is-ready {
  color: var(--solo-primary);
}
.tax-search-btn i {
  font-size: 13px;
}
.onboarding-choice {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 12px;
  width: 100%;
}
.onboarding-option {
  position: relative;
  display: flex;
  align-items: flex-start;
  gap: 10px;
  width: 100%;
  padding: 12px 34px 12px 14px;
  border: 1px solid var(--solo-border);
  border-radius: var(--solo-radius-control);
  background: var(--solo-bg-card);
  color: var(--solo-text-primary);
  font: inherit;
  text-align: left;
  cursor: pointer;
  transition: border-color 160ms ease-out, background-color 160ms ease-out;
}
.onboarding-option:hover {
  border-color: var(--solo-primary);
  background: var(--solo-bg-blue-soft);
}
.onboarding-option:focus-visible {
  outline: 2px solid var(--solo-primary);
  outline-offset: 1px;
}
.onboarding-option.active {
  border-color: var(--solo-primary);
  background: var(--solo-bg-blue-soft);
}
.onboarding-option > i:first-child {
  color: var(--solo-primary);
  font-size: 18px;
  line-height: 1.4;
}
.onboarding-copy {
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.onboarding-copy strong {
  font-size: 13px;
  font-weight: 600;
}
.onboarding-copy span {
  font-size: 12px;
  line-height: 1.4;
  color: var(--solo-text-secondary);
}
.onboarding-check {
  position: absolute;
  top: 8px;
  right: 8px;
  font-size: 16px;
  color: var(--solo-primary);
  opacity: 0;
  transition: opacity 160ms ease-out;
}
.onboarding-option.active .onboarding-check {
  opacity: 1;
}
.acquisition-row {
  margin-top: 2px;
  padding: 12px 14px;
  border: 1px solid var(--solo-border-light);
  border-radius: var(--solo-radius);
  background: var(--solo-bg-soft);
}
.acquisition-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 10px;
}
.acquisition-title {
  font-size: 13px;
  font-weight: 500;
  color: var(--solo-text-primary);
}
.acquisition-optional {
  margin-left: 6px;
  font-size: 12px;
  font-weight: 400;
  color: var(--solo-text-muted);
}
.acquisition-skip {
  border: none;
  background: transparent;
  padding: 2px 4px;
  font-size: 12px;
  color: var(--solo-text-muted);
  cursor: pointer;
  flex-shrink: 0;
  transition: color 150ms ease-out;
}
.acquisition-skip:hover {
  color: var(--solo-primary);
}
.acquisition-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.acquisition-tag {
  border: 1px solid var(--solo-border);
  border-radius: 999px;
  background: var(--solo-bg-card);
  padding: 5px 12px;
  font-size: 12.5px;
  line-height: 1.4;
  color: var(--solo-text-secondary);
  cursor: pointer;
  transition: border-color 150ms ease-out, background-color 150ms ease-out, color 150ms ease-out;
}
.acquisition-tag:hover {
  border-color: var(--solo-primary);
  color: var(--solo-primary);
}
.acquisition-tag.active {
  border-color: var(--solo-primary);
  background: var(--solo-bg-blue-soft);
  color: var(--solo-primary);
  font-weight: 600;
}
@media (max-width: 560px) {
  .onboarding-choice {
    grid-template-columns: 1fr;
  }
}
.page-header {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  margin-bottom: 24px;
}
.page-header h2 {
  margin: 0;
  font-size: 20px;
  font-weight: 600;
}
.text-muted {
  color: var(--solo-text-secondary);
  font-size: 13px;
  margin-top: 4px;
}
.company-card {
  cursor: pointer;
  position: relative;
}
.company-card .info {
  padding-right: 68px;
}
.active-card :deep(.n-card) {
  border-color: var(--solo-primary);
  background: #f0f7ff;
}
.card-main {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
}
.company-name {
  margin: 0 0 8px;
  font-size: 16px;
  font-weight: 600;
}
.tags {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}
.card-footer {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-top: 16px;
  padding-top: 12px;
  border-top: 1px solid var(--solo-border-light);
}
.date {
  font-size: 12px;
  color: var(--solo-text-muted);
}
.empty {
  margin-top: 48px;
}
/* 营业执照识别：上传入口做成一张可点击的拖放卡，状态区单独成块 */
.license-ocr {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-bottom: 16px;
}
.license-ocr-drop {
  display: flex;
  align-items: center;
  gap: 12px;
  width: 100%;
  padding: 12px 14px;
  border: 1px dashed var(--solo-border);
  border-radius: var(--solo-radius);
  background: var(--solo-bg-soft);
  text-align: left;
  cursor: pointer;
  transition: border-color 0.15s ease, background-color 0.15s ease;
}
.license-ocr-drop:hover:not(:disabled) {
  border-color: var(--solo-primary);
  background: var(--solo-bg-blue-soft);
}
.license-ocr-drop:focus-visible {
  outline: 2px solid var(--solo-primary);
  outline-offset: 2px;
}
.license-ocr-drop.is-busy {
  cursor: progress;
}
.license-ocr-drop:disabled {
  opacity: 0.72;
}
.license-ocr-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex: none;
  width: 36px;
  height: 36px;
  border-radius: 10px;
  background: var(--solo-bg-card);
  color: var(--solo-primary);
  font-size: 20px;
  box-shadow: var(--solo-shadow-sm);
}
.license-ocr-copy {
  display: flex;
  flex-direction: column;
  gap: 2px;
  flex: 1;
  min-width: 0;
}
.license-ocr-copy strong {
  font-size: 13.5px;
  font-weight: 600;
  color: var(--solo-text-primary);
}
.license-ocr-copy span {
  font-size: 12px;
  line-height: 1.5;
  color: var(--solo-text-muted);
}
.license-ocr-action {
  flex: none;
  padding-left: 8px;
  font-size: 12.5px;
  font-weight: 600;
  color: var(--solo-primary);
}
.license-ocr-input {
  display: none;
}
.license-ocr-status {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 10px 12px;
  border: 1px solid var(--solo-border-light);
  border-radius: var(--solo-radius);
  background: var(--solo-bg-card);
  font-size: 12.5px;
  line-height: 1.6;
  color: var(--solo-text-secondary);
}
.license-ocr-status-line {
  display: flex;
  align-items: flex-start;
  gap: 6px;
  margin: 0;
  color: var(--solo-text-primary);
}
.license-ocr-status-line i {
  flex: none;
  margin-top: 1px;
  font-size: 14px;
}
.license-ocr-status-line.is-muted {
  color: var(--solo-text-muted);
}
.license-ocr-status.is-success .license-ocr-status-line:first-child i {
  color: var(--solo-income);
}
.license-ocr-status.is-warn .license-ocr-status-line:first-child i {
  color: var(--solo-warning);
}
.license-ocr-status.is-error {
  border-color: var(--solo-expense-bg);
  background: var(--solo-expense-bg);
}
.license-ocr-status.is-error .license-ocr-status-line,
.license-ocr-status.is-error .license-ocr-status-line i {
  color: var(--solo-expense);
}
.license-ocr-notes {
  margin: 2px 0 0;
  padding-left: 20px;
  color: var(--solo-text-secondary);
}
.license-ocr-notes li {
  list-style: disc;
}
.is-spinning {
  display: inline-block;
  animation: license-spin 0.8s linear infinite;
}
@keyframes license-spin {
  to {
    transform: rotate(360deg);
  }
}
@media (prefers-reduced-motion: reduce) {
  .is-spinning {
    animation: none;
  }
}
.entity-type-stack {
  display: flex;
  flex-direction: column;
  align-items: stretch;
  gap: 6px;
  width: 100%;
}
.entity-type-hint {
  margin-top: 0;
  font-size: 12px;
  line-height: 1.6;
  color: var(--solo-text-muted);
}
.entity-beta-link {
  display: inline;
  padding: 0;
  border: none;
  background: transparent;
  font-size: inherit;
  line-height: inherit;
  color: var(--solo-primary);
  cursor: pointer;
}
.entity-beta-link:hover {
  text-decoration: underline;
}
.iit-cycle-field {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-top: 2px;
}
.industry-restriction-hint {
  margin-top: 6px;
  font-size: 12px;
  line-height: 1.6;
  color: var(--solo-text-muted);
}
.industry-restriction-hint.is-restricted {
  color: var(--solo-expense);
}
.industry-more-toggle {
  padding-left: 0;
  font-size: 12px;
  align-self: flex-start;
}
.card-actions {
  position: absolute;
  top: -2px;
  right: -2px;
  display: flex;
  align-items: center;
  gap: 2px;
  z-index: 1;
}
.icon-wrap {
  display: inline-flex;
}
.icon-action {
  color: var(--solo-text-muted);
  transition: color 0.15s ease, background-color 0.15s ease;
}
.icon-action:hover {
  color: var(--solo-primary);
}
.icon-action.is-danger:hover {
  color: var(--solo-expense);
}
.delete-steps {
  display: flex;
  gap: 8px;
  margin-bottom: 16px;
  font-size: 12px;
  color: var(--solo-text-muted);
}
.delete-steps span {
  padding: 2px 8px;
  border-radius: 8px;
  background: var(--solo-bg-muted, #edf0f4);
}
.delete-steps span.active {
  color: #fff;
  background: var(--solo-expense, #bd3d3d);
}
.delete-warning {
  margin: 0 0 8px;
  font-size: 14px;
  color: var(--solo-text-primary);
}
.delete-demo-note {
  margin: 0;
  font-size: 13px;
  line-height: 1.6;
  color: var(--solo-text-secondary);
}
.delete-switch-note {
  margin: 0 0 10px;
  padding: 8px 12px;
  border-radius: var(--solo-radius-control);
  border: 1px solid var(--solo-border);
  background: var(--solo-bg-blue-soft);
  font-size: 13px;
  line-height: 1.5;
  color: var(--solo-text-primary);
}
.delete-list {
  margin: 0;
  padding-left: 18px;
  font-size: 13px;
  line-height: 1.9;
  color: var(--solo-text-secondary, #586474);
}
.delete-name-hint {
  margin: 4px 0 10px;
  font-weight: 600;
}
.delete-final {
  margin: 8px 0;
  color: var(--solo-expense);
  font-weight: 600;
}
.delete-stepup {
  margin-top: 12px;
  padding-top: 12px;
  border-top: 1px dashed var(--solo-border);
}
.delete-stepup .delete-warning {
  margin: 0 0 8px;
  font-weight: 500;
}
.industry-override-link {
  padding-left: 0;
  font-size: 12px;
  margin-top: 2px;
  align-self: flex-start;
}
.industry-field {
  display: flex;
  flex-direction: column;
  align-items: stretch;
  gap: 2px;
  width: 100%;
}

.create-success-panel {
  display: flex;
  flex-direction: column;
  gap: 18px;
  padding: 4px 0 10px;
}

.create-success-header {
  display: flex;
  align-items: flex-start;
  gap: 14px;
  padding: 16px;
  background: var(--solo-bg-blue-soft);
  border: 1px solid var(--solo-border);
  border-radius: var(--solo-radius-control);
}

.create-success-header .success-icon {
  font-size: 26px;
  color: var(--solo-primary);
  flex-shrink: 0;
  margin-top: 1px;
}

.success-header-text h3 {
  margin: 0;
  font-size: 16px;
  font-weight: 650;
  color: var(--solo-text-primary);
}

.success-header-text p {
  margin: 4px 0 0;
  font-size: 13px;
  color: var(--solo-text-secondary);
  line-height: 1.5;
}

.create-success-start {
  margin: 10px 2px 0;
  font-size: 13px;
  color: var(--solo-text-secondary);
}

.next-step-cards {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.next-step-card {
  position: relative;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  padding: 16px;
  border: 1px solid var(--solo-border);
  border-radius: var(--solo-radius-control);
  background: var(--solo-bg-card);
  cursor: pointer;
  transition: all 160ms ease-out;
}

.next-step-card:hover {
  border-color: var(--solo-primary);
  background: var(--solo-bg-blue-soft);
}

.next-step-card.primary-card {
  border-color: var(--solo-primary);
}

.step-card-badge {
  position: absolute;
  top: -10px;
  left: 14px;
  background: var(--solo-primary);
  color: var(--solo-bg-card);
  font-size: 11px;
  font-weight: 600;
  padding: 1px 8px;
  border-radius: 9999px;
}

.step-card-content {
  display: flex;
  align-items: center;
  gap: 14px;
  flex: 1;
}

.step-card-content .step-icon {
  font-size: 24px;
  color: var(--solo-primary);
  flex-shrink: 0;
}

.step-text {
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.step-text strong {
  font-size: 14px;
  font-weight: 650;
  color: var(--solo-text-primary);
}

.step-text span {
  font-size: 12px;
  color: var(--solo-text-secondary);
  line-height: 1.4;
}

.success-modal-footer {
  display: flex;
  justify-content: flex-end;
}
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
.bound-phone-pill i {
  color: var(--solo-primary);
  font-size: 15px;
}
.bound-phone-num {
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}
.bound-phone-tag {
  margin-left: auto;
  font-size: 11.5px;
  color: var(--solo-text-muted);
}
.bound-phone-missing {
  font-size: 12.5px;
  color: var(--solo-expense);
  line-height: 1.5;
}
.legal-consent-note {
  margin: 0;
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
</style>
