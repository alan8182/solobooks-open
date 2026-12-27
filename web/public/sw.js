/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 *
 * 极简安全版 Service Worker（仅用于支持桌面 PWA 安装与断网友好提示）。
 *
 * 设计原则（财税软件避坑）：
 * 1. 绝不缓存 /api/*、/mcp/*、HTML、JS 或 CSS，确保账务数据、税务规则与前端发版始终最新；
 * 2. 仅在页面主导航完全断网时返回轻量离线提示，避免白屏。
 */

const OFFLINE_HTML = `<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>网络已断开 · 梭罗记账</title>
  <style>
    body { margin: 0; font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", sans-serif; background: #F6F7F9; color: #182230; display: flex; align-items: center; justify-content: center; min-height: 100vh; }
    .card { background: #FFFFFF; border: 1px solid #E5E7EB; border-radius: 12px; padding: 32px 28px; max-width: 360px; text-align: center; box-shadow: 0 4px 16px rgba(24, 34, 48, 0.06); }
    h1 { font-size: 18px; margin: 0 0 8px; }
    p { font-size: 14px; color: #636E7C; line-height: 1.6; margin: 0 0 20px; }
    button { background: #1747B0; color: #FFFFFF; border: none; border-radius: 8px; padding: 10px 20px; font-size: 14px; font-weight: 600; cursor: pointer; }
    button:hover { background: #2B66E2; }
  </style>
</head>
<body>
  <div class="card">
    <h1>当前网络未连接</h1>
    <p>梭罗记账需要联网以实时同步您的账套、发票与云端备份。请检查网络连接后重试。</p>
    <button onclick="window.location.reload()">重新连接</button>
  </div>
</body>
</html>`

self.addEventListener('install', () => {
  self.skipWaiting()
})

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) => Promise.all(keys.map((key) => caches.delete(key))))
      .then(() => self.clients.claim()),
  )
})

self.addEventListener('fetch', (event) => {
  // 仅对顶级文档导航做断网兜底；所有 API、资源与非 GET 请求完全直通网络不缓存
  if (event.request.mode !== 'navigate') return
  event.respondWith(
    fetch(event.request).catch(
      () =>
        new Response(OFFLINE_HTML, {
          status: 503,
          headers: { 'Content-Type': 'text/html; charset=utf-8' },
        }),
    ),
  )
})
