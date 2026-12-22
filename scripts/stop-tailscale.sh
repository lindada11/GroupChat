#!/usr/bin/env bash
set -euo pipefail

if ! command -v tailscale >/dev/null 2>&1; then
  echo "未找到 tailscale。"
  exit 1
fi

tailscale serve reset
echo "已停止 groupchat 的 Tailscale Serve。"
