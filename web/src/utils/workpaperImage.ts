// Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
// Licensed under the SoloBooks License v2.0.

/**
 * 审计底稿「保存为图片 / 导出 PDF」工具。
 *
 * 纯端侧实现：
 * - 图片：html-to-image 以 foreignObject 将底稿 DOM 渲染为 PNG 后直接触发下载；
 * - PDF：按需动态引入 jspdf，将高清底稿画布按 A4 纵向自动分页切图打包为 PDF 下载。
 * 两者均不经过服务器，按需动态引入避免拖累首屏包体。
 */

const DEFAULT_PIXEL_RATIO = 2

function shouldIncludeExportNode(node: HTMLElement): boolean {
  return !(node instanceof HTMLElement && node.dataset?.exportExclude === 'true')
}

export async function saveElementImage(
  node: HTMLElement,
  filename: string,
  pixelRatio = DEFAULT_PIXEL_RATIO,
): Promise<void> {
  const { toPng } = await import('html-to-image')
  const dataUrl = await toPng(node, {
    pixelRatio,
    backgroundColor: '#ffffff',
    filter: shouldIncludeExportNode,
  })

  const link = document.createElement('a')
  link.download = filename
  link.href = dataUrl
  link.click()
}

export async function saveWorkpaperImage(
  node: HTMLElement,
  serial: string,
  pixelRatio = DEFAULT_PIXEL_RATIO,
  prefix = 'SoloBooks财税穿透底稿',
): Promise<void> {
  await saveElementImage(node, `${prefix}_${serial}.png`, pixelRatio)
}

export async function saveWorkpaperPdf(
  node: HTMLElement,
  serial: string,
  pixelRatio = DEFAULT_PIXEL_RATIO,
  prefix = 'SoloBooks财税穿透底稿',
): Promise<void> {
  const [{ toCanvas }, { jsPDF }] = await Promise.all([
    import('html-to-image'),
    import('jspdf'),
  ])

  const canvas = await toCanvas(node, {
    pixelRatio,
    backgroundColor: '#ffffff',
    filter: shouldIncludeExportNode,
  })

  if (!canvas.width || !canvas.height) {
    throw new Error('底稿画布为空，无法导出 PDF')
  }

  const pdf = new jsPDF({
    orientation: 'portrait',
    unit: 'mm',
    format: 'a4',
    compress: true,
  })

  const pageWidthMm = pdf.internal.pageSize.getWidth()
  const pageHeightMm = pdf.internal.pageSize.getHeight()
  const marginMm = 10
  const contentWidthMm = pageWidthMm - marginMm * 2
  const contentHeightMm = pageHeightMm - marginMm * 2

  // 按每页可容纳的像素高度逐页切片，避免整张超长图拉伸变形
  const pxPerMm = canvas.width / contentWidthMm
  const sliceHeightPx = Math.max(1, Math.floor(contentHeightMm * pxPerMm))

  let offsetY = 0
  let pageIndex = 0
  while (offsetY < canvas.height) {
    const currentSliceHeight = Math.min(sliceHeightPx, canvas.height - offsetY)
    const pageCanvas = document.createElement('canvas')
    pageCanvas.width = canvas.width
    pageCanvas.height = currentSliceHeight
    const ctx = pageCanvas.getContext('2d')
    if (!ctx) {
      throw new Error('无法创建 PDF 分页画布')
    }
    ctx.fillStyle = '#ffffff'
    ctx.fillRect(0, 0, pageCanvas.width, pageCanvas.height)
    ctx.drawImage(
      canvas,
      0,
      offsetY,
      canvas.width,
      currentSliceHeight,
      0,
      0,
      canvas.width,
      currentSliceHeight,
    )

    const imgData = pageCanvas.toDataURL('image/png')
    const renderedHeightMm = currentSliceHeight / pxPerMm
    if (pageIndex > 0) {
      pdf.addPage()
    }
    pdf.addImage(imgData, 'PNG', marginMm, marginMm, contentWidthMm, renderedHeightMm, undefined, 'FAST')

    offsetY += currentSliceHeight
    pageIndex += 1
  }

  pdf.save(`${prefix}_${serial}.pdf`)
}
