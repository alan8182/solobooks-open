<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { useRouter } from 'vue-router'
import { NButton, NModal, NTag } from 'naive-ui'

const props = withDefaults(
  defineProps<{
    show: boolean
    hideCreateCta?: boolean
  }>(),
  {
    hideCreateCta: false,
  },
)

const emit = defineEmits<{
  'update:show': [value: boolean]
}>()

const router = useRouter()

function close() {
  emit('update:show', false)
}

function goToPlan() {
  close()
  router.push('/mine/plan')
}

function goToCreateCompany() {
  close()
  router.push('/mine/companies?create=new')
}

function openWechatHelp() {
  close()
  window.dispatchEvent(
    new CustomEvent('solo:open-beta-contact', { detail: { source: 'pricing_security_modal' } }),
  )
}
</script>

<template>
  <NModal
    :show="props.show"
    preset="card"
    title="费用、上手门槛与数据安全说明"
    style="width: 640px; max-width: 92vw;"
    :bordered="false"
    @update:show="emit('update:show', $event)"
  >
    <div class="trust-modal-body">
      <!-- 1. 费用怎么算 -->
      <section class="trust-section">
        <div class="trust-section-head">
          <span class="trust-icon is-blue"><i class="ri-price-tag-3-line" aria-hidden="true" /></span>
          <h3>1. 费用怎么算？</h3>
          <NTag size="tiny" type="success" :bordered="false">基础免费 · 无隐性套牢</NTag>
        </div>
        <ul class="trust-list">
          <li>
            <strong>免费体验版（¥0）</strong>：全功能开放（AI 记账、三张报表、申报小抄），最多建 <strong>3 个账套</strong>；首月送 20 万 AI Token（新人可 ¥1 扩容至 100 万），次月起每月 10 万 Token，流水不多可长期免费用。
          </li>
          <li>
            <strong>按需升级</strong>：<strong>云端标准版 ¥598/年</strong>（1000 万 Token/年 + 1 对 1 导旧账 + 专属答疑群）；<strong>人机双签版 ¥2,980/年</strong>（含标准版全部功能 + 会计师每季度审账与财报分析）；亦可<strong>开源免费自托管</strong>（Docker 私有化部署）。
          </li>
          <li>
            <strong>180 天无理由退费 · 无强制扣费</strong>：年付开通 180 天内不满意可申请退费（软件订阅费全额退还，仅扣除已实际交付的人工服务：旧账导入 100 元/次、会计师季度审账 500 元/次）；到期自动回落免费版，历史账本照常查看与导出。
          </li>
        </ul>
      </section>

      <!-- 2. 自己能不能记明白 -->
      <section class="trust-section">
        <div class="trust-section-head">
          <span class="trust-icon is-amber"><i class="ri-user-smile-line" aria-hidden="true" /></span>
          <h3>2. 我自己真的能记明白吗？</h3>
          <NTag size="tiny" type="info" :bordered="false">零分录门槛 · 有兜底</NTag>
        </div>
        <ul class="trust-list">
          <li>
            <strong>不用懂借贷分录</strong>：只需拖入银行流水、发票并点选业务去向，系统按《小企业会计准则》自动生成合规凭证、三张报表与申报参考小抄。
          </li>
          <li>
            <strong>不是让你一个人硬扛</strong>：卡壳随时问 AI 财务官，或
            <button type="button" class="inline-link-btn" @click="openWechatHelp">加微信免费协助配好首月账</button>；也可随时邀请自己的会计或绑定合作财税机构审账关账。
          </li>
          <li>
            <strong>已有代账也能零成本试</strong>：无需先辞掉代账，可先导 1 个月真实流水平行试记，看顺手了再决定是否切换。
          </li>
        </ul>
      </section>

      <!-- 3. 数据安不安全 -->
      <section class="trust-section">
        <div class="trust-section-head">
          <span class="trust-icon is-green"><i class="ri-shield-check-line" aria-hidden="true" /></span>
          <h3>3. 账目与流水安全吗？</h3>
          <NTag size="tiny" type="success" :bordered="false">数据 100% 归你</NTag>
        </div>
        <ul class="trust-list">
          <li>
            <strong>AI 不用你的数据训练</strong>：走商用专线 API，银行流水、发票与私账绝不入训练集；AI 只起草，每笔入账与关账的拍板权都在你手里。
          </li>
          <li>
            <strong>不碰税局密码、不擅自报税</strong>：系统仅测算税额并生成申报参考，不会私自连接电子税务局或代点申报。
          </li>
          <li>
            <strong>加密隔离、随时整包带走</strong>：全链路 TLS 1.3 加密与行级租户隔离，绝不转售隐私；凭证、明细账、余额表与三张报表随时一键导出 Excel，绝不锁客。
          </li>
        </ul>
      </section>
    </div>

    <template #footer>
      <div class="trust-modal-footer">
        <div class="trust-legal-links">
          <a href="/agreement" target="_blank" rel="noreferrer">《服务协议》</a>
          <span class="dot-sep" aria-hidden="true">·</span>
          <a href="/privacy" target="_blank" rel="noreferrer">《隐私政策》</a>
        </div>
        <div class="trust-footer-actions">
          <NButton size="small" secondary @click="goToPlan">
            查看完整套餐
          </NButton>
          <NButton v-if="!props.hideCreateCta" size="small" type="primary" @click="goToCreateCompany">
            免费建立我的企业账套
          </NButton>
          <NButton v-else size="small" type="primary" @click="close">
            我知道了
          </NButton>
        </div>
      </div>
    </template>
  </NModal>
</template>

<style scoped>
.trust-modal-body {
  display: flex;
  flex-direction: column;
  gap: 14px;
  max-height: 68vh;
  overflow-y: auto;
  padding-right: 2px;
}

.trust-section {
  padding: 14px 16px;
  border-radius: var(--solo-radius-control, 10px);
  border: 1px solid var(--solo-border);
  background: var(--solo-bg-soft);
}

.trust-section-head {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 10px;
}

.trust-section-head h3 {
  margin: 0;
  font-size: 14.5px;
  font-weight: 650;
  color: var(--solo-text-primary);
}

.trust-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 24px;
  height: 24px;
  border-radius: 6px;
  font-size: 14px;
  flex-shrink: 0;
}

.trust-icon.is-blue {
  background: var(--solo-bg-blue-soft);
  color: var(--solo-primary);
}

.trust-icon.is-amber {
  background: var(--solo-warning-bg);
  color: var(--solo-warning);
}

.trust-icon.is-green {
  background: var(--solo-income-bg);
  color: var(--solo-income);
}

.trust-list {
  margin: 0;
  padding-left: 18px;
  display: flex;
  flex-direction: column;
  gap: 6px;
  font-size: 13px;
  line-height: 1.6;
  color: var(--solo-text-secondary);
}

.trust-list strong {
  color: var(--solo-text-primary);
  font-weight: 600;
}

.inline-link-btn {
  display: inline;
  padding: 0;
  border: none;
  background: transparent;
  font: inherit;
  color: var(--solo-primary);
  cursor: pointer;
  text-decoration: underline;
  text-underline-offset: 2px;
}

.trust-modal-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.trust-legal-links {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12.5px;
  color: var(--solo-text-muted);
}

.trust-legal-links a {
  color: var(--solo-text-secondary);
  text-decoration: none;
}

.trust-legal-links a:hover {
  color: var(--solo-primary);
  text-decoration: underline;
}

.dot-sep {
  opacity: 0.6;
}

.trust-footer-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}
</style>
