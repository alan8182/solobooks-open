#!/usr/bin/env bash
# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.
#
# 一次性运维脚本：给生产机补 swap，避免构建/突发负载把 3.9G 小内存机拖到
# sshd 都无响应（2026-12-04 前端镜像构建事故）。
#
# 用法（服务器上以 root 执行，或从本地 ssh 过去执行）：
#   bash deploy/setup-swap.sh          # 默认 4G
#   bash deploy/setup-swap.sh 2048     # 指定 2G
# 回滚：swapoff /swapfile && sed -i '\#^/swapfile #d' /etc/fstab && rm /swapfile
set -euo pipefail

SIZE_MB="${1:-4096}"
SWAPFILE="${SWAPFILE:-/swapfile}"

if [ "$(id -u)" -ne 0 ]; then
    echo "需要 root 执行（sudo bash deploy/setup-swap.sh）" >&2
    exit 1
fi

if swapon --show=NAME --noheadings 2>/dev/null | grep -qx "$SWAPFILE"; then
    echo "$SWAPFILE 已启用，无需重复创建"
    free -m
    exit 0
fi

if [ ! -f "$SWAPFILE" ]; then
    echo "创建 ${SIZE_MB}MB swap：$SWAPFILE"
    fallocate -l "${SIZE_MB}M" "$SWAPFILE" 2>/dev/null \
        || dd if=/dev/zero of="$SWAPFILE" bs=1M count="$SIZE_MB" status=progress
    chmod 600 "$SWAPFILE"
    mkswap "$SWAPFILE"
fi

swapon "$SWAPFILE"
if ! grep -q "^$SWAPFILE " /etc/fstab; then
    printf '%s none swap sw 0 0\n' "$SWAPFILE" >> /etc/fstab
fi
# 小内存机优先用物理内存，swap 只做兜底
sysctl -w vm.swappiness=10 >/dev/null
grep -q '^vm.swappiness' /etc/sysctl.conf 2>/dev/null \
    || echo 'vm.swappiness=10' >> /etc/sysctl.conf

echo "完成："
free -m
