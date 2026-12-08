<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import {
  NButton,
  NFormItem,
  NInput,
  NInputNumber,
  NModal,
  NSelect,
  NSpace,
  NSpin,
  NSwitch,
  NTag,
  useDialog,
  useMessage,
} from 'naive-ui'
import {
  createBankAccountApi,
  deactivateBankAccountApi,
  fetchBankAccounts,
  updateBankAccountApi,
  type BankAccountItem,
} from '@/api/bankAccounts'
import { accountingErrorText } from '@/utils/errors'
import { isNonLtdEntityType } from '@/utils/entityTerms'
import { useAuthStore } from '@/stores/auth'
import { SoloDrawer, SoloEmpty } from '@/components/ui'

const props = defineProps<{ show: boolean }>()
const emit = defineEmits<{
  'update:show': [value: boolean]
  changed: []
}>()

const message = useMessage()
const dialog = useDialog()
const authStore = useAuthStore()
const isNonLtdEntity = computed(() => isNonLtdEntityType(authStore.currentCompany?.type))

const loading = ref(false)
const saving = ref(false)
const accounts = ref<BankAccountItem[]>([])
const showInactive = ref(false)

const editModalVisible = ref(false)
const editingId = ref<string | null>(null)
const form = ref({
  name: '',
  bank_name: '',
  account_no: '',
  account_type: 'general' as 'basic' | 'general' | 'personal_biz',
  opening_balance: 0,
  is_default: false,
  note: '',
})

const accountTypeOptions = computed(() => {
  const base = [
    { label: '基本户（基本存款账户）', value: 'basic' },
    { label: '一般户（一般存款账户）', value: 'general' },
  ]
  if (isNonLtdEntity.value) {
    base.push({ label: '经营专用个人卡（无公户个体/个独专用）', value: 'personal_biz' })
  } else if (editingId.value && form.value.account_type === 'personal_biz') {
    base.push({ label: '经营专用个人卡（存量，建议改为基本户/一般户）', value: 'personal_biz' })
  }
  return base
})

function accountTypeLabel(t: string): string {
  if (t === 'basic') return '基本户'
  if (t === 'personal_biz') return '经营专卡'
  return '一般户'
}

function accountTypeTag(t: string): 'info' | 'warning' | 'default' {
  if (t === 'basic') return 'info'
  if (t === 'personal_biz') return 'warning'
  return 'default'
}

const visibleAccounts = computed(() =>
  showInactive.value ? accounts.value : accounts.value.filter(a => a.isActive),
)
const activeCount = computed(() => accounts.value.filter(a => a.isActive).length)
const activeOpeningTotal = computed(() =>
  accounts.value
    .filter(a => a.isActive)
    .reduce((sum, a) => sum + Number(a.openingBalance || 0), 0),
)

function formatMoney(value: unknown) {
  return `¥${Number(value || 0).toLocaleString('zh-CN', {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  })}`
}

async function loadAccounts() {
  loading.value = true
  try {
    const res = await fetchBankAccounts(true)
    accounts.value = res.items || []
  } catch (err) {
    message.error(accountingErrorText(err, '加载银行账户失败'))
  } finally {
    loading.value = false
  }
}

watch(
  () => props.show,
  (visible) => {
    if (visible) loadAccounts()
  },
)

function openCreate() {
  editingId.value = null
  form.value = {
    name: '',
    bank_name: '',
    account_no: '',
    account_type: activeCount.value === 0 ? 'basic' : 'general',
    opening_balance: 0,
    is_default: activeCount.value === 0,
    note: '',
  }
  editModalVisible.value = true
}

function openEdit(item: BankAccountItem) {
  editingId.value = item.id
  form.value = {
    name: item.name,
    bank_name: item.bankName || '',
    account_no: item.accountNo || '',
    account_type: item.accountType || 'general',
    opening_balance: Number(item.openingBalance || 0),
    is_default: Boolean(item.isDefault),
    note: item.note || '',
  }
  editModalVisible.value = true
}

async function handleSave() {
  if (!form.value.name.trim()) {
    message.warning('请填写账户名称，如「招商银行基本户」')
    return
  }
  saving.value = true
  try {
    if (editingId.value) {
      await updateBankAccountApi(editingId.value, { ...form.value })
      message.success('银行账户已更新')
    } else {
      await createBankAccountApi({ ...form.value })
      message.success('银行账户已添加')
    }
    editModalVisible.value = false
    await loadAccounts()
    emit('changed')
  } catch (err) {
    message.error(accountingErrorText(err, '保存失败'))
  } finally {
    saving.value = false
  }
}

async function handleSetDefault(item: BankAccountItem) {
  try {
    await updateBankAccountApi(item.id, { is_default: true })
    message.success(`已将「${item.name}」设为默认账户`)
    await loadAccounts()
    emit('changed')
  } catch (err) {
    message.error(accountingErrorText(err, '设置失败'))
  }
}

function confirmDeactivate(item: BankAccountItem) {
  dialog.warning({
    title: '停用对公银行账户',
    content: `确定停用「${item.name}」吗？停用前该账户当前余额须为 ¥0.00，历史已导入流水仍会完整保留。`,
    positiveText: '确认停用',
    negativeText: '取消',
    onPositiveClick: async () => {
      try {
        await deactivateBankAccountApi(item.id)
        message.success(`已停用「${item.name}」`)
        await loadAccounts()
        emit('changed')
      } catch (err) {
        message.error(accountingErrorText(err, '停用失败'))
      }
    },
  })
}
</script>

<template>
  <SoloDrawer
    :show="show"
    title="对公银行账户管理"
    :width="560"
    @update:show="emit('update:show', $event)"
  >
    <div class="ba-intro">
      <p>
        仅 1 个对公账户时无需额外选择；添加第 2 个及以上账户后，导入流水将支持按卡区分与自动认卡，月度余额核对按账户分别校验连续性并汇总核对 1002 银行存款。
      </p>
      <div class="ba-toolbar">
        <div class="ba-summary">
          启用账户 <strong>{{ activeCount }}</strong> 个
          <template v-if="activeCount >= 2">
            · 期初余额合计 <strong>{{ formatMoney(activeOpeningTotal) }}</strong>
          </template>
        </div>
        <NSpace align="center" :size="10">
          <NSwitch v-model:value="showInactive" size="small">
            <template #checked>含已停用</template>
            <template #unchecked>仅启用</template>
          </NSwitch>
          <NButton type="primary" size="small" @click="openCreate">
            + 添加银行账户
          </NButton>
        </NSpace>
      </div>
    </div>

    <NSpin :show="loading">
      <SoloEmpty
        v-if="visibleAccounts.length === 0 && !loading"
        variant="hint"
        title="暂未配置自定义对公账户"
        description="单账户公司直接导入流水即可；有基本户 + 一般户时可在这里添加并填好账号后 4 位。"
      >
        <template #action>
          <NButton type="primary" size="small" @click="openCreate">添加第一个账户</NButton>
        </template>
      </SoloEmpty>

      <div v-else class="ba-list">
        <div
          v-for="item in visibleAccounts"
          :key="item.id"
          class="ba-card"
          :class="{ 'is-inactive': !item.isActive }"
        >
          <div class="ba-card-head">
            <div class="ba-card-title">
              <span class="ba-name">{{ item.name }}</span>
              <NTag size="small" :bordered="false" :type="accountTypeTag(item.accountType)">
                {{ accountTypeLabel(item.accountType) }}
              </NTag>
              <NTag v-if="item.isDefault" size="small" :bordered="false" type="success">
                默认
              </NTag>
              <NTag v-if="!item.isActive" size="small" :bordered="false" type="warning">
                已停用
              </NTag>
            </div>
            <NSpace :size="4">
              <NButton v-if="item.isActive && !item.isDefault" size="tiny" quaternary @click="handleSetDefault(item)">
                设为默认
              </NButton>
              <NButton size="tiny" quaternary @click="openEdit(item)">编辑</NButton>
              <NButton
                v-if="item.isActive && activeCount > 1"
                size="tiny"
                quaternary
                type="error"
                @click="confirmDeactivate(item)"
              >
                停用
              </NButton>
            </NSpace>
          </div>
          <div class="ba-card-meta">
            <span v-if="item.bankName">{{ item.bankName }}</span>
            <span v-if="item.accountNo">账号 {{ item.accountNo }}</span>
            <span v-else class="ba-muted">未填账号（填写尾号或完整账号可在导流水时自动认卡）</span>
          </div>
          <div class="ba-card-footer">
            <span>建账期初余额：<strong>{{ formatMoney(item.openingBalance) }}</strong></span>
            <span v-if="item.note" class="ba-note">{{ item.note }}</span>
          </div>
        </div>
      </div>
    </NSpin>

    <NModal
      v-model:show="editModalVisible"
      :title="editingId ? '编辑银行账户' : '添加对公银行账户'"
      preset="card"
      style="width: min(480px, 92vw);"
    >
      <NFormItem label="账户名称" required>
        <NInput v-model:value="form.name" placeholder="如：招商银行基本户 / 工商银行一般户8831" />
      </NFormItem>
      <NFormItem label="开户银行">
        <NInput v-model:value="form.bank_name" placeholder="如：招商银行、工商银行、杭州银行" />
      </NFormItem>
      <NFormItem label="银行账号（或尾号 4 位）">
        <NInput v-model:value="form.account_no" placeholder="用于导入网银流水时自动匹配，防导串卡" />
      </NFormItem>
      <NFormItem label="账户类型">
        <NSelect v-model:value="form.account_type" :options="accountTypeOptions" />
      </NFormItem>
      <NFormItem label="建账期初余额（元）">
        <NInputNumber
          v-model:value="form.opening_balance"
          :precision="2"
          style="width: 100%;"
          placeholder="用于期中建账衔接与无流水沉睡户余额兜底"
        />
      </NFormItem>
      <NFormItem label="设为默认账户">
        <NSwitch v-model:value="form.is_default" />
      </NFormItem>
      <NFormItem label="备注">
        <NInput v-model:value="form.note" placeholder="可选，如：社保扣款专户 / 授信还款户" />
      </NFormItem>
      <template #footer>
        <NSpace justify="end">
          <NButton @click="editModalVisible = false">取消</NButton>
          <NButton type="primary" :loading="saving" @click="handleSave">保存</NButton>
        </NSpace>
      </template>
    </NModal>
  </SoloDrawer>
</template>

<style scoped>
.ba-intro {
  margin-bottom: 16px;
  padding: 12px 14px;
  border-radius: var(--solo-radius-control);
  background: var(--solo-bg-soft);
  border: 1px solid var(--solo-border-light);
}
.ba-intro p {
  margin: 0 0 10px;
  font-size: 12.5px;
  line-height: 1.6;
  color: var(--solo-text-secondary);
}
.ba-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
}
.ba-summary {
  font-size: 12.5px;
  color: var(--solo-text-primary);
}
.ba-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.ba-card {
  padding: 12px 14px;
  border-radius: var(--solo-radius-card);
  border: 1px solid var(--solo-border-light);
  background: var(--solo-bg-card);
}
.ba-card.is-inactive {
  opacity: 0.65;
}
.ba-card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.ba-card-title {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}
.ba-name {
  font-size: 14px;
  font-weight: 600;
  color: var(--solo-text-primary);
}
.ba-card-meta {
  margin-top: 6px;
  display: flex;
  gap: 12px;
  flex-wrap: wrap;
  font-size: 12.5px;
  color: var(--solo-text-secondary);
}
.ba-muted {
  color: var(--solo-text-muted);
}
.ba-card-footer {
  margin-top: 8px;
  padding-top: 8px;
  border-top: 1px dashed var(--solo-border-light);
  display: flex;
  justify-content: space-between;
  gap: 8px;
  font-size: 12.5px;
  color: var(--solo-text-secondary);
  font-variant-numeric: tabular-nums;
}
.ba-note {
  color: var(--solo-text-muted);
}
</style>
