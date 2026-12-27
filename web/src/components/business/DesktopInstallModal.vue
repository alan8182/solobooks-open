<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { computed, ref } from 'vue'
import { NButton, NModal, useMessage } from 'naive-ui'
import { usePwaInstall } from '@/composables/usePwaInstall'

const props = defineProps<{ show: boolean }>()
const emit = defineEmits<{ 'update:show': [value: boolean] }>()

const message = useMessage()
const installing = ref(false)
const { canDirectInstall, browserKind, osKind, triggerInstall } = usePwaInstall()

const visible = computed({
  get: () => props.show,
  set: (v: boolean) => emit('update:show', v),
})

const manualSteps = computed<string[]>(() => {
  if (browserKind.value === 'edge') {
    return [
      '点击浏览器地址栏右侧的「应用安装」图标（或右上角「…」菜单 →「应用」→「将此站点作为应用安装」）。',
      '点击「安装」，桌面与任务栏会自动生成「梭罗记账」独立图标，以后双击即可直接打开。',
    ]
  }
  if (browserKind.value === 'chrome') {
    return [
      '点击浏览器地址栏右侧的「安装」图标（或右上角「⋮」菜单 →「投放、保存和分享」→「将页面作为应用安装」）。',
      '确认安装后，桌面会自动创建「梭罗记账」图标，打开即为无地址栏的独立软件窗口。',
    ]
  }
  if (browserKind.value === 'safari' && osKind.value === 'mac') {
    return [
      '在顶部菜单栏点击「文件」→「添加到程序坞…」（需要 macOS Sonoma 及以上版本的 Safari）。',
      '确认名称为「梭罗记账」并点击「添加」，即可像本地应用一样从程序坞随时一键打开。',
    ]
  }
  return [
    '推荐使用 Chrome 或 Microsoft Edge 打开本页面，点击地址栏右侧的「安装」图标即可生成桌面应用。',
    '安装后数据与网页端、微信小程序实时同步，无需手动升级，也不占用本地磁盘空间。',
  ]
})

async function handleDirectInstall() {
  installing.value = true
  try {
    const result = await triggerInstall()
    if (result === 'accepted') {
      message.success('已安装到桌面，之后可直接双击桌面图标打开')
      visible.value = false
    } else if (result === 'dismissed') {
      message.info('已取消安装，您随时可以从顶部栏再次安装')
    }
  } finally {
    installing.value = false
  }
}
</script>

<template>
  <NModal
    v-model:show="visible"
    preset="card"
    title="安装「梭罗记账」到电脑桌面"
    :style="{ width: '480px', maxWidth: '92vw' }"
    :bordered="false"
  >
    <div class="desktop-install-body">
      <div class="desktop-install-hero">
        <img src="/pwa-192x192.png" alt="梭罗记账图标" class="desktop-install-icon" />
        <div class="desktop-install-copy">
          <div class="desktop-install-title">像本地财务软件一样，双击桌面随时打开</div>
          <p class="desktop-install-desc">
            独立应用窗口运行，不再在浏览器标签页里翻找；账套与云端、微信小程序实时同步，并支持随时导出完整归档包留存本地。
          </p>
        </div>
      </div>

      <div v-if="canDirectInstall" class="desktop-install-action-box">
        <NButton
          type="primary"
          size="large"
          block
          :loading="installing"
          @click="handleDirectInstall"
        >
          立即安装到桌面
        </NButton>
        <p class="desktop-install-footnote">
          无需下载传统安装包，几秒内自动在桌面创建图标，后续功能静默升级。
        </p>
      </div>

      <div v-else class="desktop-install-steps">
        <div class="desktop-install-steps-title">两步添加到桌面</div>
        <ol class="desktop-install-list">
          <li v-for="(step, idx) in manualSteps" :key="idx">
            {{ step }}
          </li>
        </ol>
      </div>
    </div>
  </NModal>
</template>

<style scoped>
.desktop-install-body {
  display: flex;
  flex-direction: column;
  gap: 18px;
}

.desktop-install-hero {
  display: flex;
  align-items: flex-start;
  gap: 14px;
  padding: 14px;
  border-radius: 10px;
  background: var(--solo-bg-soft);
  border: 1px solid var(--solo-border);
}

.desktop-install-icon {
  width: 52px;
  height: 52px;
  border-radius: 12px;
  flex-shrink: 0;
  border: 1px solid var(--solo-border);
  background: var(--solo-bg-card);
}

.desktop-install-copy {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.desktop-install-title {
  font-size: 14.5px;
  font-weight: 600;
  color: var(--solo-text-primary);
}

.desktop-install-desc {
  margin: 0;
  font-size: 13px;
  line-height: 1.6;
  color: var(--solo-text-secondary);
}

.desktop-install-action-box {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.desktop-install-footnote {
  margin: 0;
  font-size: 12px;
  color: var(--solo-text-muted);
  text-align: center;
}

.desktop-install-steps {
  padding: 14px 16px;
  border-radius: 10px;
  background: var(--solo-bg-blue-soft);
  border: 1px solid var(--solo-border);
}

.desktop-install-steps-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--solo-primary);
  margin-bottom: 8px;
}

.desktop-install-list {
  margin: 0;
  padding-left: 18px;
  display: flex;
  flex-direction: column;
  gap: 8px;
  font-size: 13px;
  line-height: 1.6;
  color: var(--solo-text-primary);
}
</style>
