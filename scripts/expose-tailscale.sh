#!/usr/bin/env bash
set -euo pipefail

if ! command -v tailscale >/dev/null 2>&1; then
  echo "未找到 tailscale。请先安装 macOS 客户端：https://tailscale.com/download/mac"
  exit 1
fi

if ! tailscale status >/dev/null 2>&1; then
  echo "Tailscale 尚未登录或当前未连接。请先打开 Tailscale 完成登录。"
  exit 1
fi

echo "正在把 groupchat:8770 暴露到你的 Tailscale 私有网络……"
tailscale serve --bg 8770
echo
echo "手机端入口（手机也需要登录同一个 Tailscale 网络）："
tailscale serve status
