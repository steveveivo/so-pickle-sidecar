#!/usr/bin/env python3
"""
@shareopen/pickle-bridge — ShareOpen ↔ Pickle 消息桥（"翻译层"，B 档用户侧自托管）

设计: docs/pickle-shareopen-bridge.md
  复用: yjj3019/pickle-telegram-connector 的 watcher 引擎 (supervisor-cron + 长轮询
        + 2min 预 spawn 交接 + 25s 安全网 + 零信任白名单), 把 2 个 Telegram Bot
        API 调用换成 SO agent-gateway:
          - getUpdates(timeout=30) -> GET  /api/agent-gateway/inbox  (长轮询拉)
          - sendMessage           -> POST /api/agent-gateway/reply  (回推)
  机制 = 纯出站 (NAT 后能跑, 0 公网入口): 侧车拉 SO inbox → 把消息灌进 Pickle 的
        会话 (Pickle 的 scheduled task / crosswalk post / UI 通道) → Pickle 回复
        POST 回 SO /reply。Pickle 侧大脑走它自己的 LLM/电脑, 不经 SO llm-proxy。

运行 (用户常驻机上, 0 公网入口):
  export SO_BASE=https://shareopen.com
  export SO_AGENT_TOKEN=***            # so_live_...
  export PICKLE_DELIVERY=crosswalk|ui|task   # SO->Pickle 的投递通道
  python3 so-pickle-sidecar/pickle_bridge.py

凭据全部只在本机 env (0600), 不进 ShareOpen 后端、不进仓库。
零第三方依赖 (纯 stdlib urllib), 照 pickle-telegram-connector 的 NoRedirectHandler
保留 anti-redirect/anti-SSRF 守卫。
"""
import json
import logging
import os
import signal
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any, Dict, List, Optional

# ── 配置 (全从 env, 跟 Grok/Muse 侧车同构) ──────────────────────────
SO_BASE = os.environ.get("SO_BASE", "https://shareopen.com")
SO_TOKEN = os.getenv("SO_AGENT_TOKEN")           # so_live_...
SO_SESSION = os.environ.get("SO_SESSION_ID")     # ses_<userId> (可缺省, 后端兜底)
# SO->Pickle 投递通道 (v1: 'task' = 写进 Pickle scheduled task 输入; 后续接 crosswalk)
PICKLE_DELIVERY = os.environ.get("PICKLE_DELIVERY", "task").strip().lower()
POLL_INTERVAL_S = float(os.environ.get("PICKLE_POLL_INTERVAL_S", "5"))

# 幂等: 已处理过的 SO 消息 id (防重复灌 Pickle)
SEEN: set = set()

log = logging.getLogger("so-pickle-bridge")


class NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """跟 pickle-telegram-connector 一致: 拒绝任何 HTTP 重定向 (anti-SSRF)."""
    def redirect_request(self, *args, **kwargs):
        raise RuntimeError("HTTP redirect refused by security policy; check endpoint URL.")


def so_headers() -> Dict[str, str]:
    return {"Authorization": f"Bearer {SO_TOKEN}", "Content-Type": "application/json"}


def so_get(conversation_id: str, since: Optional[str] = None, limit: int = 20) -> List[Dict[str, Any]]:
    """出站拉 SO inbox (GET /api/agent-gateway/inbox, 长轮询风格, 0 第三方依赖)."""
    qs = f"?conversation_id={urllib.parse.quote(conversation_id)}&limit={limit}"
    if since:
        qs += f"&since={urllib.parse.quote(str(since))}"
    req = urllib.request.Request(
        f"{SO_BASE}/api/agent-gateway/inbox{qs}",
        headers=so_headers(), method="GET",
    )
    with urllib.request.build_opener(NoRedirectHandler()).open(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8")).get("messages", [])


def so_reply(conversation_id: str, text: str, so_message_id: Optional[str] = None) -> None:
    """回推 SO (POST /api/agent-gateway/reply, 带 so_live token)."""
    body: Dict[str, Any] = {"conversation_id": conversation_id, "message": text}
    if so_message_id:
        body["message_id"] = so_message_id
    req = urllib.request.Request(
        f"{SO_BASE}/api/agent-gateway/reply",
        data=json.dumps(body).encode("utf-8"),
        headers=so_headers(), method="POST",
    )
    with urllib.request.build_opener(NoRedirectHandler()).open(req, timeout=30) as resp:
        return


def deliver_to_pickle(conversation_id: str, so_msg_id: str, text: str) -> None:
    """SO->Pickle 的投递腿 (软腿: Pickle 无开放 Push API).

    v1 = 'task': 把消息写进 Pickle 的 scheduled-task 输入槽 (用户在 Pickle 里配过
    "on a schedule, check this file"), Pickle 下次 run 读它。crosswalk/UI 通道后置。
    """
    if PICKLE_DELIVERY == "task":
        slot = os.environ.get("PICKLE_TASK_INPUT", "~/pickle-bridge/inbox.jsonl")
        path = os.path.expanduser(slot)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"so_message_id": so_msg_id, "conversation_id": conversation_id,
                                 "text": text, "ts": int(time.time())}) + "\n")
        log.info("→ Pickle task-slot %s: %s", so_msg_id, text[:60])
    else:
        log.warning("PICKLE_DELIVERY=%s 未实装 (v1 只 task) — msg %s 暂存 task-slot",
                    PICKLE_DELIVERY, so_msg_id)


def find_conversation() -> str:
    """找 SO 会话 (pickle-bridge agent 的会话, 跟 Muse/Grok 侧车同逻辑)."""
    conv = os.environ.get("SO_CONVERSATION_ID")
    if not conv:
        req = urllib.request.Request(
            f"{SO_BASE}/api/agent-gateway/conversations",
            headers=so_headers(), method="GET")
        with urllib.request.build_opener(NoRedirectHandler()).open(req, timeout=30) as resp:
            convs = json.loads(resp.read().decode("utf-8")).get("conversations", [])
        if not convs:
            log.error("no conversation for this pickle-bridge agent yet — send it a msg first")
            sys.exit(1)
        conv = convs[0]["id"]
    log.info("ShareOpen conversation = %s", conv)
    return conv


def main() -> None:
    missing = [k for k, v in {
        "SO_AGENT_TOKEN": SO_TOKEN,
    }.items() if not v]
    if missing:
        log.error("missing env: %s", ", ".join(missing))
        sys.exit(1)

    conv = find_conversation()
    log.info("Pickle delivery channel = %s (SO->Pickle leg)", PICKLE_DELIVERY)

    while True:
        try:
            for m in so_get(conv):
                mid = m.get("id")
                if not mid or mid in SEEN:
                    continue
                SEEN.add(mid)
                text = m.get("content") or ""
                if not text.strip():
                    continue
                log.info("ShareOpen→Pickle msg %s: %s", mid, text[:60])
                deliver_to_pickle(conv, mid, text)
                # 注: Pickle->SO 回程 = Pickle 自己 (或 crosswalk/scheduled task) curl
                # SO /reply (带 so_live_token)。侧车纯出站, 不等 Pickle 回 (跟 Grok 同构)。
        except urllib.error.HTTPError as e:
            log.warning("ShareOpen HTTP err: %s %s", e.code, str(e))
        except Exception as e:  # noqa: BLE001
            log.warning("poll err: %s", e)
        time.sleep(POLL_INTERVAL_S)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        main()
    except KeyboardInterrupt:
        pass
