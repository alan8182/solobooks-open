<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { NButton, NCard, NProgress, NSpin } from 'naive-ui'
import { use } from 'echarts/core'
import { CanvasRenderer } from 'echarts/renderers'
import { LineChart } from 'echarts/charts'
import { GridComponent, TooltipComponent } from 'echarts/components'
import VChart from 'vue-echarts'
import { useAuthStore } from '@/stores/auth'
import { useUsageStore } from '@/stores/usage'
import { aiSceneLabel } from '@/utils/constants'
import { formatTokens } from './planHelpers'

use([CanvasRenderer, LineChart, GridComponent, TooltipComponent])

const props = withDefaults(
  defineProps<{
    defaultExpanded?: boolean
    /** 嵌入到 PlanOverviewCard 内时无外层卡片边框，且不重复展示大号本月消耗数字 */
    embedded?: boolean
  }>(),
  {
    defaultExpanded: false,
    embedded: false,
  },
)

const authStore = useAuthStore()
const usageStore = useUsageStore()

const expanded = ref(props.defaultExpanded)

watch(
  () => props.defaultExpanded,
  (val) => {
    if (val) expanded.value = true
  },
)

const usageLoading = computed(() => usageStore.loading)
const currentMonth = computed(
  () =>
    usageStore.summary?.currentMonth ?? {
      calls: 0,
      promptTokens: 0,
      completionTokens: 0,
      totalTokens: 0,
    },
)
const previousMonth = computed(
  () =>
    usageStore.summary?.previousMonth ?? {
      calls: 0,
      promptTokens: 0,
      completionTokens: 0,
      totalTokens: 0,
    },
)
const usageScenes = computed(() => usageStore.summary?.byScene ?? [])
const usageDaily = computed(() => usageStore.summary?.daily ?? [])
const maxSceneTokens = computed(() =>
  Math.max(1, ...usageScenes.value.map((row) => row.totalTokens)),
)

const usageChartOption = computed(() => ({
  tooltip: { trigger: 'axis' },
  grid: { left: 48, right: 12, top: 14, bottom: 22 },
  xAxis: {
    type: 'category',
    data: usageDaily.value.map((d) => d.date.slice(5)),
    axisTick: { show: false },
    axisLabel: { interval: 9, fontSize: 10 },
  },
  yAxis: { type: 'value', axisLabel: { fontSize: 10 } },
  series: [
    {
      name: '消耗 tokens',
      type: 'line',
      smooth: true,
      data: usageDaily.value.map((d) => d.totalTokens),
      itemStyle: { color: '#1747b0' },
      areaStyle: { color: 'rgba(23, 71, 176, 0.08)' },
    },
  ],
}))

const scopeTipText = computed(() => {
  if (!authStore.canManageBilling) {
    return '统计口径：上方套餐额度为当前协助企业所有者的账套额度；下方折线与场景分布展示当前周期内您本人的 AI 调用明细。'
  }
  return '统计口径：当前周期内本人全部 AI 功能（AI 财务官对话、智能记账、多模态票据识别、报表洞察等）的 token 消耗，跨账套合并计算。'
})
</script>

<template>
  <component
    :is="embedded ? 'div' : NCard"
    :id="embedded ? undefined : 'ai-usage'"
    :bordered="embedded ? undefined : false"
    :class="embedded ? 'usage-embedded' : 'usage-panel-card mb-4'"
  >
    <div class="usage-panel-head" @click="expanded = !expanded">
      <div class="usage-panel-title-wrap">
        <h4>本月 AI 用量明细</h4>
        <span class="usage-panel-brief">
          本月已调用 <strong>{{ currentMonth.calls ?? 0 }}</strong> 次
          <template v-if="!embedded">
            · 消耗 <strong>{{ formatTokens(currentMonth.totalTokens ?? 0) }}</strong> tokens
          </template>
          <template v-if="(previousMonth.totalTokens ?? 0) > 0">
            · 上月 {{ formatTokens(previousMonth.totalTokens ?? 0) }}
          </template>
        </span>
      </div>
      <NButton text size="small" class="toggle-detail-btn" @click.stop="expanded = !expanded">
        {{ expanded ? '收起明细' : '查看趋势与场景分布' }}
        <i :class="expanded ? 'ri-arrow-up-s-line' : 'ri-arrow-down-s-line'" />
      </NButton>
    </div>

    <div v-if="expanded" class="usage-panel-body">
      <NSpin :show="usageLoading" size="small">
        <div v-if="usageDaily.length" class="usage-chart-wrap">
          <div class="usage-sub-title">近 30 天消耗趋势</div>
          <VChart :option="usageChartOption" autoresize class="usage-chart-canvas" />
        </div>

        <div v-if="usageScenes.length" class="usage-scenes">
          <div class="usage-sub-title">按功能场景分布</div>
          <div v-for="row in usageScenes" :key="row.scene" class="usage-scene-row">
            <span class="scene-name">{{ aiSceneLabel(row.scene) }}</span>
            <NProgress
              class="scene-bar"
              type="line"
              :percentage="Math.round((row.totalTokens / maxSceneTokens) * 100)"
              :show-indicator="false"
              :height="6"
              border-radius="3px"
            />
            <span class="scene-tokens">{{ formatTokens(row.totalTokens) }}</span>
          </div>
        </div>
        <div v-else class="usage-empty">本月还没有 AI 使用记录，去「AI 财务官」试试连续记账吧。</div>

        <div class="usage-tip">
          <i class="ri-information-line" />
          {{ scopeTipText }}
        </div>
      </NSpin>
    </div>
  </component>
</template>

<style scoped>
.mb-4 {
  margin-bottom: 16px;
}

.usage-panel-card {
  border-radius: var(--solo-radius-lg);
  border: 1px solid var(--solo-border);
  background: var(--solo-bg-card);
}

.usage-embedded {
  margin-top: 14px;
  padding-top: 12px;
  border-top: 1px solid var(--solo-border-light);
}

.usage-panel-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  cursor: pointer;
  user-select: none;
}

.usage-panel-title-wrap {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 10px;
  min-width: 0;
}

.usage-panel-title-wrap h4 {
  margin: 0;
  font-size: 13.5px;
  font-weight: 650;
  color: var(--solo-text-primary);
}

.usage-panel-brief {
  font-size: 12.5px;
  color: var(--solo-text-muted);
  font-variant-numeric: tabular-nums;
}

.usage-panel-brief strong {
  color: var(--solo-text-primary);
  font-weight: 600;
}

.toggle-detail-btn {
  flex-shrink: 0;
  font-size: 12.5px;
  color: var(--solo-primary);
}

.usage-panel-body {
  margin-top: 12px;
}

.usage-sub-title {
  font-size: 12px;
  font-weight: 600;
  color: var(--solo-text-secondary);
  margin-bottom: 6px;
}

.usage-chart-wrap {
  margin-bottom: 12px;
}

.usage-chart-canvas {
  width: 100%;
  height: 124px;
}

.usage-scenes {
  margin-top: 8px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.usage-scene-row {
  display: flex;
  align-items: center;
  gap: 10px;
}

.scene-name {
  width: 96px;
  flex-shrink: 0;
  font-size: 12.5px;
  color: var(--solo-text-secondary);
}

.scene-bar {
  flex: 1;
  min-width: 0;
}

.scene-tokens {
  width: 88px;
  flex-shrink: 0;
  text-align: right;
  font-size: 12px;
  color: var(--solo-text-muted);
  font-variant-numeric: tabular-nums;
}

.usage-empty {
  margin-top: 8px;
  font-size: 12.5px;
  color: var(--solo-text-muted);
  background: var(--solo-bg-soft);
  border-radius: var(--solo-radius);
  padding: 10px 12px;
}

.usage-tip {
  display: flex;
  align-items: flex-start;
  gap: 6px;
  margin-top: 12px;
  font-size: 12px;
  color: var(--solo-text-muted);
  background: var(--solo-bg-soft);
  border-radius: var(--solo-radius);
  padding: 8px 12px;
  line-height: 1.45;
}

@media (max-width: 640px) {
  .usage-panel-head {
    flex-direction: column;
    align-items: flex-start;
    gap: 8px;
  }
}
</style>
