<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { NButton, NModal } from 'naive-ui'

const show = ref(false)
const OPEN_BETA_CONTACT_EVENT = 'solo:open-beta-contact'

function onOpenBetaContact() {
  show.value = true
}

onMounted(() => {
  window.addEventListener(OPEN_BETA_CONTACT_EVENT, onOpenBetaContact)
})

onBeforeUnmount(() => {
  window.removeEventListener(OPEN_BETA_CONTACT_EVENT, onOpenBetaContact)
})
</script>

<template>
  <NModal
    v-model:show="show"
    preset="card"
    title="梭罗记账 · 公测群"
    class="beta-contact-modal"
    :style="{ width: '420px', maxWidth: '92vw', borderRadius: '20px' }"
  >
    <div class="beta-contact-body">
      <p class="beta-lead">
        当前是公测版本，遇到问题不用自己扛。
      </p>
      <p class="beta-desc">
        扫码加我微信，<strong>备注「记账」</strong>，我会拉你进公测群。
        群里有会计师和工程师，记账、报税、折旧、摊销问题都可以直接问。
      </p>
      <div class="beta-qr-wrap">
        <img
          src="/wechat-beta-qr.png"
          alt="微信公测群二维码"
          class="beta-qr"
        />
      </div>
      <p class="beta-tip">添加时请备注「记账」，方便我快速通过。</p>
    </div>
    <template #footer>
      <div class="beta-footer">
        <NButton type="primary" @click="show = false">我知道了</NButton>
      </div>
    </template>
  </NModal>
</template>

<style scoped>
.beta-contact-body {
  color: var(--solo-text-secondary);
}

.beta-lead {
  margin: 0 0 8px;
  font-size: 14px;
  font-weight: 600;
  color: var(--solo-text-primary);
}

.beta-desc {
  margin: 0 0 16px;
  font-size: 13px;
  line-height: 1.7;
}

.beta-desc strong {
  color: var(--solo-primary);
}

.beta-qr-wrap {
  display: flex;
  justify-content: center;
  padding: 10px;
  border: 1px solid var(--solo-border-light);
  border-radius: 16px;
  background: var(--solo-bg-card);
}

.beta-qr {
  width: min(250px, 68vw);
  aspect-ratio: 882 / 914;
  object-fit: contain;
  display: block;
}

.beta-tip {
  margin: 12px 0 0;
  text-align: center;
  font-size: 12px;
  color: var(--solo-text-muted);
}

.beta-footer {
  display: flex;
  justify-content: flex-end;
}
</style>
