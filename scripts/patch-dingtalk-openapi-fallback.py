#!/usr/bin/env python3
"""把 fork 私有的 DingTalk「机器人 OpenAPI 主动发送」补回 catalog 插件。

背景（2026-12-05 第四十六轮同步后发现）：
上游 `69330b0988c` 把 DingTalk 移出 core，改由 `hermes-labs-plugins#dingtalk` 提供。插件版
`adapter.send()` 在没有 `session_webhook` 时直接返回失败：

    if not session_webhook:
        return SendResult(success=False, error="No valid session_webhook available. Reply must follow an incoming message.")

而 `session_webhook` 只在**收到入站消息后**才有 —— cron / home-channel 的主动投递永远拿不到它。
fork 的 `b03fc4483f5 feat(dingtalk): persist contact cache + OpenAPI fallback for standalone/cron sends`
正是为这条路加的 OpenAPI 主动发送，随核心文件一起被上游删除。

本脚本把该路径补回插件（幂等，标记 `hermes-dingtalk-openapi-fallback`）：

* 群会话（`chat_id` 形如 `cid…`）→ `POST /v1.0/robot/groupMessages/send`，`openConversationId = chat_id`
* 单聊（DM）→ `POST /v1.0/robot/oToMessages/batchSend`，需要该会话的 `sender_staff_id`
  （插件版没有 fork 的 contact cache，因此重启后的 DM 主动投递会给出明确错误而不是静默失败）

用法：
    python3 scripts/patch-dingtalk-openapi-fallback.py            # 默认 ~/.hermes/plugins/dingtalk
    python3 scripts/patch-dingtalk-openapi-fallback.py --home DIR  # 指定 home（profile）
插件升级会覆盖 adapter.py —— 升级后重跑本脚本（`.clinerules/10-fork-private-deltas.md` R4 有记）。
"""
from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

MARKER = "hermes-dingtalk-openapi-fallback"

OLD_BLOCK = '''        if not session_webhook:
            logger.warning("[%s] No valid session_webhook for chat_id=%s", self.name, chat_id)
            return SendResult(success=False, error="No valid session_webhook available. Reply must follow an incoming message.")
'''

NEW_BLOCK = '''        if not session_webhook:
            # hermes-dingtalk-openapi-fallback: 主动推送（cron / home delivery）没有 session webhook，
            # 必须由应用机器人走 OpenAPI 主动发送；上游 Labs 插件砍掉了这条路径，fork 用它补回。
            return await self._send_via_robot_openapi(chat_id, content)
'''

ANCHOR = "    async def send_typing(self, chat_id: str, metadata=None) -> None:"



METHOD = '''    async def _send_via_robot_openapi(self, chat_id: str, content: str) -> SendResult:
        """hermes-dingtalk-openapi-fallback: proactive send when no session webhook exists.

        群聊 -> POST /v1.0/robot/groupMessages/send（openConversationId == chat_id，形如 cid…）
        DM   -> POST /v1.0/robot/oToMessages/batchSend（需要会话里的 sender_staff_id；插件版没有
                contact cache，重启后的 DM 主动投递明确报错，而不是静默失败）
        """
        if not self._http_client:
            return SendResult(success=False, error="HTTP client not initialized")
        logger.info("[%s] No session_webhook for chat_id=%s — sending via robot OpenAPI", self.name, chat_id[:24])
        message = self._message_contexts.get(chat_id)
        robot_code = (getattr(message, "robot_code", None) or self._robot_code) if message else self._robot_code
        if message is not None:
            is_group = str(getattr(message, "conversation_type", "1")) == "2"
            recipient_staff = getattr(message, "sender_staff_id", "") or ""
        else:
            # 重启 / 主动（cron）上下文：读 fork 的 contact cache（state/dingtalk_contacts.json，
            # profile 感知），它的 is_group/staff_id 决定走群还是单聊。上游插件没有这份缓存。
            contact: dict = {}
            try:
                from hermes_constants import get_hermes_home
                contacts_path = get_hermes_home() / "state" / "dingtalk_contacts.json"
                contact = (json.loads(contacts_path.read_text(encoding="utf-8")).get(chat_id) or {})
            except Exception:
                contact = {}
            is_group = bool(contact.get("is_group", str(chat_id).startswith("cid")))
            recipient_staff = contact.get("staff_id", "") or ""
        if not is_group and not recipient_staff:
            return SendResult(success=False, error=(
                "No sender_staff_id on record for this DM — DingTalk OpenAPI cannot proactively start "
                "a chat; wait for the user to message the bot once"))
        token = await self._get_access_token()
        if not token:
            return SendResult(success=False, error="Failed to obtain access token")
        msg_param = {"title": "Hermes", "text": self._normalize_markdown(content[: self.MAX_MESSAGE_LENGTH])}
        body = {"robotCode": robot_code, "msgKey": "sampleMarkdown",
                "msgParam": json.dumps(msg_param, ensure_ascii=False)}
        url = "https://api.dingtalk.com/v1.0/robot/groupMessages/send"
        if is_group:
            body["openConversationId"] = chat_id
        else:
            url = "https://api.dingtalk.com/v1.0/robot/oToMessages/batchSend"
            body["userIds"] = [recipient_staff]
        headers = {"x-acs-dingtalk-access-token": token, "Content-Type": "application/json"}
        try:
            resp = await self._http_client.post(url, json=body, headers=headers, timeout=20.0)
            if resp.status_code < 300:
                logger.info("[%s] OpenAPI sampleMarkdown sent (%s)", self.name, "group" if is_group else "dm")
                return SendResult(success=True, message_id=uuid.uuid4().hex[:12])
            logger.warning("[%s] OpenAPI send failed HTTP %d: %s", self.name, resp.status_code, resp.text[:300])
            return SendResult(success=False, error=f"HTTP {resp.status_code}: {resp.text[:200]}")
        except Exception as e:
            logger.error("[%s] OpenAPI send error: %s", self.name, e)
            return SendResult(success=False, error=str(e))

'''


def patch_adapter(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    if MARKER in text:
        return "already applied"
    if OLD_BLOCK not in text:
        return "SKIP: 未找到插件版的 session_webhook 早退块（上游可能已改结构，需人工复核）"
    if ANCHOR not in text:
        return "SKIP: 未找到 send_typing 锚点（上游可能已改结构，需人工复核）"
    patched = text.replace(OLD_BLOCK, NEW_BLOCK, 1)
    patched = patched.replace(ANCHOR, METHOD + ANCHOR, 1)
    backup = path.with_suffix(path.suffix + ".pre-openapi-fallback")
    if not backup.exists():
        shutil.copy2(path, backup)
    path.write_text(patched, encoding="utf-8")
    return f"applied (backup: {backup.name})"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--home", default=str(Path.home() / ".hermes"),
                    help="Hermes home（默认 ~/.hermes；profile 用 ~/.hermes/profiles/<name>）")
    args = ap.parse_args()
    adapter = Path(args.home).expanduser() / "plugins" / "dingtalk" / "adapter.py"
    if not adapter.is_file():
        print(f"no adapter at {adapter} (dingtalk 插件未安装？)")
        return 1
    result = patch_adapter(adapter)
    print(f"{adapter}: {result}")
    return 0 if not result.startswith("SKIP") else 2


if __name__ == "__main__":
    sys.exit(main())
