<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { h } from 'vue'
import { NButton, NDataTable, NDrawer, NDrawerContent, type DataTableColumns } from 'naive-ui'
import type { BillingOrder } from '@/api/billing'
import { SoloStatusBadge } from '@/components/ui'
import { ORDER_STATUS_META } from './planHelpers'

defineProps<{
  show: boolean
  orders: BillingOrder[]
  loading: boolean
}>()

const emit = defineEmits<{
  'update:show': [value: boolean]
  refresh: []
}>()

function formatDateTime(raw?: string | null): string {
  if (!raw) return '—'
  return raw.replace('T', ' ').slice(0, 19)
}

const orderColumns: DataTableColumns<BillingOrder> = [
  {
    title: '订单号',
    key: 'orderNo',
    minWidth: 190,
    render: (row) => h('span', { class: 'order-mono' }, row.orderNo),
  },
  {
    title: '商品',
    key: 'subject',
    minWidth: 210,
    render: (row) =>
      h('span', { class: 'order-subject' }, [
        h('span', null, row.subject),
        row.orderType === 'token_topup'
          ? h('span', { class: 'order-type-chip' }, 'AI 点数')
          : row.orderType === 'first_month_promo'
            ? h('span', { class: 'order-type-chip' }, '新人特惠')
            : null,
      ]),
  },
  {
    title: '金额',
    key: 'amount',
    width: 110,
    align: 'right',
    render: (row) => `¥${row.amount}`,
  },
  {
    title: '支付渠道',
    key: 'channel',
    width: 95,
    render: (row) => (row.channel === 'wechat' ? '微信支付' : '支付宝'),
  },
  {
    title: '状态',
    key: 'status',
    width: 115,
    render: (row) => {
      const meta = ORDER_STATUS_META[row.status] ?? { label: row.status, tone: 'neutral' as const }
      return h(SoloStatusBadge, { tone: meta.tone, size: 'small' }, { default: () => meta.label })
    },
  },
  {
    title: '创建时间',
    key: 'createdAt',
    width: 165,
    render: (row) => formatDateTime(row.createdAt),
  },
  {
    title: '开通时间',
    key: 'activatedAt',
    width: 165,
    render: (row) => formatDateTime(row.activatedAt),
  },
]
</script>

<template>
  <NDrawer
    :show="show"
    placement="right"
    :width="840"
    style="max-width: 94vw;"
    @update:show="(v: boolean) => emit('update:show', v)"
  >
    <NDrawerContent closable>
      <template #header>
        <div class="orders-drawer-header">
          <span>我的订单</span>
          <NButton size="small" secondary :loading="loading" @click="emit('refresh')">
            <template #icon><i class="ri-refresh-line" /></template>
            刷新订单
          </NButton>
        </div>
      </template>
      <NDataTable
        :columns="orderColumns"
        :data="orders"
        :loading="loading"
        :bordered="false"
        size="small"
        :scroll-x="780"
      >
        <template #empty>
          <div class="orders-empty">暂无在线订单记录</div>
        </template>
      </NDataTable>
    </NDrawerContent>
  </NDrawer>
</template>

<style scoped>
.orders-drawer-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  width: 100%;
  padding-right: 12px;
}

.orders-empty {
  padding: 24px 0;
  color: var(--solo-text-muted);
  font-size: 13px;
  text-align: center;
}

:deep(.order-mono) {
  font-family: monospace;
  font-size: 12.5px;
}

:deep(.order-subject) {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}

:deep(.order-type-chip) {
  padding: 0 6px;
  border-radius: 4px;
  background: var(--solo-primary-soft);
  color: var(--solo-primary);
  font-size: 11px;
  line-height: 18px;
}
</style>
