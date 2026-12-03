// Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks license v2.0.

import type { Guide } from './types'

/**
 * 查历史社保申报明细，用于「社保公积金比例」的截图识别。
 *
 * 入口和社保申报在同一个地方（地方特色 → 社保业务 → 社保费申报缴纳），
 * 「单位社保费申报缴费查询」在右侧，进去选费款所属期后能打开申报明细。
 * 只适用于已经缴过社保的单位：新单位要先申报一次才有明细。
 *
 * 截图由产品内实测截取（浙江电子税务局），其他省份菜单同名但位置可能不同。
 */
export const socialRatesScreenshotGuide: Guide = {
  id: 'social-rates-screenshot',
  title: '社保缴费明细截图怎么找',
  summary: '在电子税务局查历史社保申报明细，整表截图后粘贴到「社保公积金比例」，自动识别单位与个人比例。',
  updatedAt: '2026-12',
  notice: '只适用于已经缴过社保的单位；新单位先提交一次申报，扣款后才有明细可查。',
  entry: {
    label: '去电子税务局',
    url: 'https://12366.chinatax.gov.cn/bsfw/onlinetaxation/main',
    hint: '在「主体管理」填好注册地就能直达本省；没填时先在地图上选省份',
    companyRegion: true,
  },
  steps: [
    {
      title: '顶部【地方特色】→【社保业务】→【社保费申报缴纳】',
      text: '社保申报和缴费查询在同一个入口。进入【社保业务】后，找到【社保费申报缴纳】区域。',
      images: [
        {
          src: '/guides/social-rates-screenshot/01.webp',
          alt: '电子税务局社保业务页，红框标出【单位社保费申报缴费查询】入口',
          width: 1200,
          height: 587,
        },
      ],
    },
    {
      title: '点【单位社保费申报缴费查询】，打开【查看申报明细】',
      text: '选择要查的费款所属期，进入【查看申报明细】，把整张明细表截图（含费种、缴费基数、费率、应缴费额），回到「社保公积金比例」按 Ctrl+V 粘贴。',
      tip: '截图不用裁得很干净，AI 会自己对齐；但要确保缴费基数和费率两列完整，否则识别不出比例。',
      images: [
        {
          src: '/guides/social-rates-screenshot/02.webp',
          alt: '社保申报明细表：费种、缴费基数、费率、应缴费额等列',
          width: 1200,
          height: 484,
        },
      ],
    },
  ],
}
