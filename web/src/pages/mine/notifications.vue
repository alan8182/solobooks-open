<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { computed, h, onMounted, reactive, ref, watch } from 'vue'
import {
  NAlert,
  NButton,
  NCollapse,
  NCollapseItem,
  NDataTable,
  NInput,
  NSpin,
  NSwitch,
  NTag,
  useMessage,
} from 'naive-ui'
import type { DataTableColumns } from 'naive-ui'
import { SoloEmpty } from '@/components/ui'
import { useAuthStore } from '@/stores/auth'
import {
  fetchNotificationLogs,
  fetchNotificationPreferences,
  saveNotificationPreferences,
  sendTestNotification,
  type NotificationLogItem,
  type NotificationPreferences,
} from '@/api/notifications'
import {
  channelLabel,
  detectWebhookProvider,
  eventTypeLabel,
  formatRemindDays,
  isValidNotificationEmail,
  logStatusLabel,
  parseRemindDays,
} from '@/utils/notification'

const message = useMessage()
const authStore = useAuthStore()

const loading = ref(false)
const saving = ref(false)
const testing = ref(false)
const logsLoading = ref(false)

const prefs = ref<NotificationPreferences | null>(null)
const logs = ref<NotificationLogItem[]>([])
const selectedDays = ref<number[]>([7, 3, 1])

const form = reactive({
  enabled: true,
  remindPendingActions: true,
  remindHighTodos: true,
  webhookUrl: '',
  email: '',
})

const dayPresets = [
  { label: '提前 7 天', value: 7 },
  { label: '提前 3 天', value: 3 },
  { label: '提前 1 天', value: 1 },
  { label: '当天 0 天', value: 0 },
]

const currentCompanyName = computed(() => {
  const co = authStore.companies.find((c) => c.company_id === authStore.currentCompanyId)
  return co?.name || '当前账套'
})

const webhookState = computed(() => detectWebhookProvider(form.webhookUrl))
const emailValid = computed(() => isValidNotificationEmail(form.email))

const webhookTagType = computed<'default' | 'success' | 'error'>(() => {
  if (!form.webhookUrl.trim()) return 'default'
  return webhookState.value.valid ? 'success' : 'error'
})

function extractErrorDetail(err: unknown, fallback: string): string {
  const resp = err as { response?: { data?: { detail?: unknown } }; message?: string }
  const detail = resp?.response?.data?.detail
  if (typeof detail === 'string' && detail.trim()) return detail
  if (resp?.message) return resp.message
  return fallback
}

function applyPrefs(data: NotificationPreferences) {
  prefs.value = data
  form.enabled = Boolean(data.enabled)
  form.remindPendingActions = Boolean(data.remind_pending_actions)
  form.remindHighTodos = Boolean(data.remind_high_todos)
  form.webhookUrl = data.webhook_url || ''
  form.email = data.email || ''
  selectedDays.value = parseRemindDays(data.tax_remind_days)
}

async function loadLogs() {
  logsLoading.value = true
  try {
    const res = await fetchNotificationLogs(20)
    logs.value = res.items || []
  } catch (err) {
    message.error(extractErrorDetail(err, '加载发送记录失败'))
  } finally {
    logsLoading.value = false
  }
}

async function loadAll() {
  loading.value = true
  try {
    const [prefRes, logRes] = await Promise.all([
      fetchNotificationPreferences(),
      fetchNotificationLogs(20),
    ])
    applyPrefs(prefRes)
    logs.value = logRes.items || []
  } catch (err) {
    message.error(extractErrorDetail(err, '加载提醒设置失败'))
  } finally {
    loading.value = false
  }
}

function toggleDay(day: number) {
  if (selectedDays.value.includes(day)) {
    if (selectedDays.value.length <= 1) {
      message.warning('至少保留 1 个提醒节点')
      return
    }
    selectedDays.value = selectedDays.value.filter((d) => d !== day)
  } else {
    selectedDays.value = [...selectedDays.value, day].sort((a, b) => b - a)
  }
}

async function persistForm(): Promise<boolean> {
  if (!webhookState.value.valid) {
    message.warning(webhookState.value.label)
    return false
  }
  if (prefs.value?.smtp_configured && !emailValid.value) {
    message.warning('请输入正确的接收邮箱地址')
    return false
  }
  saving.value = true
  try {
    const updated = await saveNotificationPreferences({
      enabled: form.enabled,
      tax_remind_days: formatRemindDays(selectedDays.value),
      remind_pending_actions: form.remindPendingActions,
      remind_high_todos: form.remindHighTodos,
      webhook_url: form.webhookUrl.trim(),
      webhook_type: 'auto',
      email: form.email.trim(),
    })
    applyPrefs(updated)
    return true
  } catch (err) {
    message.error(extractErrorDetail(err, '保存失败，请重试'))
    return false
  } finally {
    saving.value = false
  }
}

async function handleSave() {
  const ok = await persistForm()
  if (ok) {
    message.success('提醒设置已保存')
  }
}

async function handleTest() {
  const ok = await persistForm()
  if (!ok) return
  testing.value = true
  try {
    const res = await sendTestNotification()
    const failedItems = (res.results || []).filter((r) => r.status === 'failed' && r.reason)
    if (res.ok) {
      if (failedItems.length) {
        const detail = failedItems.map((r) => `${channelLabel(r.channel)}: ${r.reason}`).join('；')
        message.warning(`部分通道已发送成功；${detail}`)
      } else {
        message.success(res.message || '测试提醒已发送')
      }
    } else {
      const detail = failedItems.map((r) => `${channelLabel(r.channel)}: ${r.reason}`).join('；')
      message.warning(detail || res.message || '发送失败，请检查通道配置')
    }
    await loadLogs()
  } catch (err) {
    message.error(extractErrorDetail(err, '测试发送失败'))
  } finally {
    testing.value = false
  }
}

function formatLogTime(iso?: string): string {
  if (!iso) return '—'
  return iso.slice(0, 16).replace('T', ' ')
}

const logColumns: DataTableColumns<NotificationLogItem> = [
  {
    title: '时间',
    key: 'created_at',
    width: 145,
    render: (row) => h('span', { class: 'mono-num' }, formatLogTime(row.created_at)),
  },
  {
    title: '类型',
    key: 'event_type',
    width: 96,
    render: (row) =>
      h(
        NTag,
        { size: 'tiny', bordered: false },
        { default: () => eventTypeLabel(row.event_type) },
      ),
  },
  {
    title: '提醒标题',
    key: 'title',
    ellipsis: { tooltip: true },
    render: (row) => row.title || '主动提醒',
  },
  {
    title: '通道',
    key: 'channel',
    width: 92,
    render: (row) => channelLabel(row.channel),
  },
  {
    title: '状态',
    key: 'status',
    width: 92,
    render: (row) => {
      const type =
        row.status === 'sent' ? 'success' : row.status === 'failed' ? 'error' : 'default'
      return h(NTag, { size: 'small', type, bordered: false }, { default: () => logStatusLabel(row.status) })
    },
  },
  {
    title: '说明',
    key: 'error_message',
    width: 180,
    ellipsis: { tooltip: true },
    render: (row) => row.error_message || '—',
  },
]

watch(
  () => authStore.currentCompanyId,
  () => {
    void loadAll()
  },
)

onMounted(() => {
  void loadAll()
})
</script>

<template>
  <div class="notifications-page">
    <div class="page-header">
      <div class="title-section">
        <h2>消息提醒</h2>
        <p class="subtitle">
          配置报税征期与紧急待办推送通道（按当前账套「{{ currentCompanyName }}」生效）
        </p>
      </div>
      <div class="header-actions">
        <NButton :loading="testing" :disabled="loading || saving || testing" @click="handleTest">
          <template #icon><i class="ri-send-plane-line" /></template>
          保存并发送测试
        </NButton>
        <NButton
          type="primary"
          :loading="saving"
          :disabled="loading || saving || testing"
          @click="handleSave"
        >
          保存设置
        </NButton>
      </div>
    </div>

    <NSpin :show="loading">
      <!-- 卡片一：提醒触发规则 -->
      <section class="solo-card mb-4">
        <div class="card-section-title">提醒触发规则</div>

        <div class="switch-row">
          <div class="switch-info">
            <div class="row-title">启用主动提醒</div>
            <div class="row-desc">按日扫描临近报税征期、待确认草稿与高优账务异常</div>
          </div>
          <NSwitch v-model:value="form.enabled" />
        </div>

        <NAlert v-if="!form.enabled" type="warning" :show-icon="true" class="paused-alert">
          当前账套的主动提醒已暂停，开启后将恢复按以下规则推送（下方已填通道配置会保留）。
        </NAlert>

        <div class="rule-body" :class="{ muted: !form.enabled }">
          <div class="row-divider" />

          <div class="switch-row">
            <div class="switch-info">
              <div class="row-title">待确认草稿提醒</div>
              <div class="row-desc">AI 财务官或拍票生成待确认草稿时提醒处理</div>
            </div>
            <NSwitch v-model:value="form.remindPendingActions" />
          </div>

          <div class="row-divider" />

          <div class="switch-row">
            <div class="switch-info">
              <div class="row-title">紧急账务待办提醒</div>
              <div class="row-desc">出现逾期未申报或高优账务异常时提醒</div>
            </div>
            <NSwitch v-model:value="form.remindHighTodos" />
          </div>

          <div class="row-divider" />

          <div class="days-block">
            <div class="days-header">
              <div class="row-title">报税征期提前提醒</div>
              <span class="days-count">已选 {{ selectedDays.length }} 个节点</span>
            </div>
            <div class="day-chips">
              <button
                v-for="item in dayPresets"
                :key="item.value"
                type="button"
                class="day-chip"
                :class="{ active: selectedDays.includes(item.value) }"
                @click="toggleDay(item.value)"
              >
                {{ item.label }}
              </button>
            </div>
          </div>
        </div>
      </section>

      <!-- 卡片二：群机器人通知 -->
      <section class="solo-card mb-4">
        <div class="card-header-line">
          <div>
            <div class="card-section-title no-margin">群机器人通知（企微 / 飞书 / 钉钉）</div>
            <div class="card-section-sub">零审核、不限次数，适合直接推送到老板或财务工作群</div>
          </div>
          <NTag size="small" :type="webhookTagType" :bordered="false">
            {{ webhookState.label }}
          </NTag>
        </div>

        <div class="field-block">
          <label class="field-label" for="webhook-url-input">群机器人 Webhook 地址</label>
          <NInput
            id="webhook-url-input"
            v-model:value="form.webhookUrl"
            clearable
            :maxlength="512"
            :status="form.webhookUrl.trim() && !webhookState.valid ? 'error' : undefined"
            placeholder="https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=..."
          />
          <div v-if="form.webhookUrl.trim() && !webhookState.valid" class="field-error">
            {{ webhookState.label }}
          </div>
          <div v-else class="field-hint">
            仅支持企业微信（qyapi.weixin.qq.com）、飞书/Lark（open.feishu.cn / open.larksuite.com）、钉钉（oapi.dingtalk.com）官方 HTTPS 地址。
          </div>
        </div>

        <NCollapse class="guide-collapse">
          <NCollapseItem title="三步获取企微 / 飞书 / 钉钉群机器人 Webhook" name="guide">
            <div class="guide-list">
              <div class="guide-item">
                <span class="guide-badge">企业微信</span>
                <span>进入目标群 → 右上角群设置 → 群机器人 → 添加机器人 → 复制 Webhook 地址。</span>
              </div>
              <div class="guide-item">
                <span class="guide-badge">飞书</span>
                <span>进入目标群 → 群设置 → 群机器人 → 添加自定义机器人 → 复制 Webhook 地址。</span>
              </div>
              <div class="guide-item">
                <span class="guide-badge">钉钉</span>
                <span>
                  进入目标群 → 群设置 → 机器人 → 添加自定义机器人 → 安全设置勾选
                  <b>「自定义关键词」并填写「提醒」</b>
                  （本系统全部通知标题均含「提醒」），复制 Webhook 地址。
                </span>
              </div>
            </div>
          </NCollapseItem>
        </NCollapse>

        <div class="wx-status-strip">
          <i class="ri-wechat-line" />
          <span class="wx-status-text">
            微信小程序订阅消息：
            <b>{{ prefs?.wechat_bound ? '已绑定微信' : '未绑定微信' }}</b>
            · 当前可推送额度
            <b class="mono-num">{{ prefs?.wx_subscribe_credits ?? 0 }}</b> 次
            （需在微信小程序「我的 → 消息提醒」中授权续订）
          </span>
        </div>
      </section>

      <!-- 卡片三：邮件通知（仅当服务端配置了 SMTP 发信时展示） -->
      <section v-if="prefs?.smtp_configured" class="solo-card mb-4">
        <div class="card-header-line">
          <div>
            <div class="card-section-title no-margin">邮件通知（兜底通道）</div>
            <div class="card-section-sub">与群机器人并行发送，留空则不启用邮件提醒</div>
          </div>
          <NTag size="small" type="success" :bordered="false">
            SMTP 已就绪
          </NTag>
        </div>

        <div class="field-block">
          <label class="field-label" for="notify-email-input">接收邮箱（选填）</label>
          <NInput
            id="notify-email-input"
            v-model:value="form.email"
            clearable
            :maxlength="255"
            :status="form.email.trim() && !emailValid ? 'error' : undefined"
            placeholder="boss@company.com"
          />
          <div v-if="form.email.trim() && !emailValid" class="field-error">
            请输入有效的邮箱格式
          </div>
        </div>
      </section>

      <!-- 卡片四：最近发送记录 -->
      <section class="solo-card">
        <div class="card-header-line">
          <div>
            <div class="card-section-title no-margin">最近发送记录</div>
            <div class="card-section-sub">展示当前账套最近 20 条推送流水</div>
          </div>
          <NButton size="tiny" quaternary :loading="logsLoading" @click="loadLogs">
            <template #icon><i class="ri-refresh-line" /></template>
            刷新
          </NButton>
        </div>

        <NDataTable
          :columns="logColumns"
          :data="logs"
          :loading="logsLoading"
          :bordered="false"
          striped
          size="small"
        >
          <template #empty>
            <SoloEmpty
              variant="hint"
              title="暂无发送记录"
              :description="
                prefs?.smtp_configured
                  ? '填好群机器人 Webhook 或邮箱后，可点击右上角「保存并发送测试」验证通路。'
                  : '填好群机器人 Webhook 后，可点击右上角「保存并发送测试」验证通路。'
              "
            />
          </template>
        </NDataTable>
      </section>
    </NSpin>
  </div>
</template>

<style scoped>
.notifications-page {
  max-width: var(--page-width-narrow);
  margin: 0 auto;
  padding: 8px 16px 48px;
}

.page-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
  margin-bottom: 20px;
}

.title-section h2 {
  margin: 0;
  font-size: 22px;
  font-weight: 700;
  color: var(--solo-text-primary);
}

.title-section .subtitle {
  margin: 4px 0 0;
  font-size: 13px;
  color: var(--solo-text-muted);
}

.header-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}

.mb-4 {
  margin-bottom: 16px;
}

.solo-card {
  background: var(--solo-bg-card);
  border: 1px solid var(--solo-border);
  border-radius: var(--solo-radius-lg);
  padding: 20px;
}

.card-section-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--solo-text-secondary);
  margin-bottom: 14px;
  letter-spacing: 0.3px;
}

.card-section-title.no-margin {
  margin-bottom: 2px;
}

.card-section-sub {
  font-size: 12.5px;
  color: var(--solo-text-muted);
}

.card-header-line {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 14px;
}

.switch-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  padding: 4px 0;
}

.switch-info {
  flex: 1;
  min-width: 0;
}

.row-title {
  font-size: 14px;
  font-weight: 600;
  color: var(--solo-text-primary);
}

.row-desc {
  font-size: 12.5px;
  color: var(--solo-text-muted);
  margin-top: 2px;
  line-height: 1.45;
}

.row-divider {
  height: 1px;
  background: var(--solo-border-light);
  margin: 12px 0;
}

.paused-alert {
  margin-top: 12px;
}

.rule-body.muted {
  opacity: 0.6;
}

.days-block {
  padding-top: 2px;
}

.days-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 10px;
}

.days-count {
  font-size: 12px;
  color: var(--solo-text-muted);
  font-variant-numeric: tabular-nums;
}

.day-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.day-chip {
  appearance: none;
  border: 1px solid var(--solo-border);
  background: var(--solo-bg-soft);
  color: var(--solo-text-secondary);
  border-radius: var(--solo-radius);
  padding: 6px 14px;
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
  transition: all 0.15s ease;
}

.day-chip:hover {
  border-color: var(--solo-primary);
  color: var(--solo-primary);
}

.day-chip.active {
  background: var(--solo-bg-blue-soft);
  border-color: var(--solo-primary);
  color: var(--solo-primary);
  font-weight: 600;
}

.field-block {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.field-label {
  font-size: 13px;
  font-weight: 500;
  color: var(--solo-text-secondary);
}

.field-hint {
  font-size: 12px;
  color: var(--solo-text-muted);
  line-height: 1.45;
}

.field-error {
  font-size: 12px;
  color: var(--solo-expense);
}

.guide-collapse {
  margin-top: 14px;
  padding-top: 12px;
  border-top: 1px solid var(--solo-border-light);
}

.guide-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  font-size: 12.5px;
  color: var(--solo-text-secondary);
  line-height: 1.55;
}

.guide-item {
  display: flex;
  align-items: flex-start;
  gap: 8px;
}

.guide-badge {
  flex-shrink: 0;
  display: inline-block;
  padding: 1px 8px;
  border-radius: var(--solo-radius);
  background: var(--solo-bg-soft);
  border: 1px solid var(--solo-border-light);
  color: var(--solo-text-primary);
  font-size: 12px;
  font-weight: 600;
}

.wx-status-strip {
  margin-top: 14px;
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 10px 12px;
  border-radius: var(--solo-radius);
  background: var(--solo-bg-soft);
  font-size: 12.5px;
  color: var(--solo-text-secondary);
}

.wx-status-strip i {
  font-size: 16px;
  color: var(--solo-income);
  flex-shrink: 0;
}

.mono-num {
  font-variant-numeric: tabular-nums;
}
</style>
