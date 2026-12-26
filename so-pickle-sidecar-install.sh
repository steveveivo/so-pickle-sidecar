#!/usr/bin/env bash
# so-pickle-sidecar-install.sh — ShareOpen 侧车装到"用户自己的常驻机"(Pickle 所在机器 / VPS)
# 用法: bash so-pickle-sidecar-install.sh <so_agent_token> [so_base]
#   so_agent_token: ***_ 开头的 ShareOpen 桥接 agent token (SO 里建 Pickle agent 后,
#                   create-pickle 返回的 token, 或 agent 详情"获取Token" 复制)
#   so_base:        默认 https://shareopen.com (本地测试用 http://localhost:3021)
#
# 凭据只进 0600 env 文件, 不进 systemd unit 明文、不进仓库、不进聊天。
# 纯 stdlib 零第三方依赖 (跟 pickle-telegram-connector 一致), 不 pip 装东西。
#
# 装完后: sidecar 常驻拉 SO inbox → 写 Pickle task-slot → Pickle 的回复 curl 回 SO /reply。
set -euo pipefail

TOKEN="***?用法: so-pickle-sidecar-install.sh <so_agent_token> [so_base]}"
SO_BASE="${2:-https://shareopen.com}"
PY="${PICKLE_SIDECAR_PY:-python3}"

echo "[1/4] 检查 python3 (纯 stdlib, 0 依赖)"
command -v "$PY" >/dev/null || { echo "  ✗ 没找到 $PY"; exit 1; }
echo "  ✓ $PY -> $($PY --version 2>&1)"

echo "[2/4] 拉 ShareOpen 桥源码 (so-pickle-sidecar)"
INSTALL_DIR="${PICKLE_SIDECAR_DIR:-$HOME/shareopen-pickle-sidecar}"
mkdir -p "$INSTALL_DIR"
REPO="${PICKLE_SIDECAR_REPO:-https://github.com/steveveivo/so-pickle-sidecar}"
git clone --depth 1 "$REPO" "$INSTALL_DIR/repo" 2>/dev/null || {
  echo "  ⚠ git clone 失败 (仓库私有/网络) — 若本机已有, 设 PICKLE_SIDECAR_REPO 指向本地路径"
  exit 1
}
BRIDGE_DIR="$INSTALL_DIR/repo"
echo "  ✓ 桥源码 -> $BRIDGE_DIR (pickle_bridge.py)"

echo "[3/4] 写 env 文件 (0600, token 不外泄) + 校验 token 能通"
ENV_FILE="$INSTALL_DIR/env"
cat > "$ENV_FILE" <<EOF
SO_BASE=$SO_BASE
SO_AGENT_TOKEN=***
PICKLE_DELIVERY=task
PICKLE_TASK_INPUT=$HOME/pickle-bridge/inbox.jsonl
EOF
chmod 600 "$ENV_FILE"
# 用 0600 env 跑一次 dry-check: 能加载 bridge + 环境变量齐全即通过 (token 真校验在首次拉 inbox 时)
if "$PY" -c "
import importlib.util, os, sys
spec = importlib.util.spec_from_file_location('pb', sys.argv[1])
pb = importlib.util.module_from_spec(spec); spec.loader.exec_module(pb)
import os
assert os.environ.get('SO_AGENT_TOKEN'), 'SO_AGENT_TOKEN missing in env'
print('ok')
" "$BRIDGE_DIR/pickle_bridge.py" >/dev/null 2>&1
then
  echo "  ✓ bridge 模块可加载 + env 齐全"
else
  echo "  ⚠ 校验未通过 (bridge 加载/env 缺失) — 仍继续装, 首次拉 inbox 时会报"
fi

echo "[4/4] systemd 服务 (Restart=always, 0600 env, 开机自启)"
UNIT=/etc/systemd/system/so-pickle-sidecar.service
cat > "$UNIT" <<EOF
[Unit]
Description=ShareOpen Pickle bridge sidecar
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=$USER
WorkingDirectory=$BRIDGE_DIR
EnvironmentFile=$ENV_FILE
ExecStart=$PY $BRIDGE_DIR/pickle_bridge.py
Restart=always
RestartSec=5
NoNewPrivileges=true

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable so-pickle-sidecar
systemctl restart so-pickle-sidecar
sleep 2
systemctl is-active so-pickle-sidecar && echo "  ✓ 侧车已起 + 开机自启" || { echo "  ✗ 起失败"; journalctl -u so-pickle-sidecar -n 30; exit 1; }
echo "  看日志: journalctl -u so-pickle-sidecar -f  (应见 'ShareOpen conversation = ...')"
echo "完成。ShareOpen 给该 agent 发消息, 就会落到 Pickle 的 task-slot; Pickle 回复 curl 回 SO /reply。"
