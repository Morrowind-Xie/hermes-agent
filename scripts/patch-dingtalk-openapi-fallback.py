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

第二段（标记 `hermes-dingtalk-media-upload`）把**本地媒体**补回：插件版 `send_document` /
`send_image_file` 硬编码拒绝本地文件（会话 webhook 不支持附件）。fork 曾在 `7869a37b9b9`
（2026-10-01 第十八轮）实现过，随 2026-12-04 平台移出 core 一起消失。本段：

* 上传：`POST oapi.dingtalk.com/media/upload?access_token=…&type=file|image`（**旧版**端点；与
  `_get_access_token()` 的 gettoken token 配套。v1.0 `robot/messageFiles/upload` 实测 404）
* 发送：`msgKey=sampleFile`（`mediaId` / `fileName` / `fileType`）/ `sampleImageMsg`（`photoURL`），
  群走 `groupMessages/send`、DM 走 `oToMessages/batchSend`（群/DM 判定读 contact cache，不能用
  `cid` 前缀猜 —— 钉钉 DM 的 openConversationId 也是 `cid…`）

实测（2026-12-06）：上传 `errcode=0` + `batchSend` HTTP 200，用户钉钉实收 `hermes-probe.txt`。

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

MEDIA_MARKER = "hermes-dingtalk-media-upload"

MEDIA_OLD = '''    async def send_image_file(self, chat_id: str, image_path: str, caption: Optional[str] = None, reply_to: Optional[str] = None, metadata=None, **kwargs) -> SendResult:
        """Webhook replies cannot upload local images."""
        return SendResult(success=False, error=_NO_LOCAL_UPLOAD % ("image uploads", "media upload"))

    async def send_document(self, chat_id: str, file_path: str, caption: Optional[str] = None, file_name: Optional[str] = None, reply_to=None, metadata=None, **kwargs) -> SendResult:
        """Webhook replies cannot upload local files."""
        return SendResult(success=False, error=_NO_LOCAL_UPLOAD % ("file attachments", "message send"))
'''

MEDIA_NEW = '''    async def send_image_file(self, chat_id: str, image_path: str, caption: Optional[str] = None, reply_to: Optional[str] = None, metadata=None, **kwargs) -> SendResult:
        """hermes-dingtalk-media-upload: 本地图片 -> media/upload -> sampleImageMsg。"""
        media_id, err = await self._upload_media_v2(image_path, "image", 10 * 1024 * 1024)
        if err:
            return SendResult(success=False, error=err)
        return await self._send_file_message_v2(chat_id, "sampleImageMsg", {"photoURL": media_id}, caption)

    async def send_document(self, chat_id: str, file_path: str, caption: Optional[str] = None, file_name: Optional[str] = None, reply_to=None, metadata=None, **kwargs) -> SendResult:
        """hermes-dingtalk-media-upload: 本地文件 -> media/upload -> sampleFile。"""
        import os
        name = file_name or os.path.basename(file_path)
        suffix = name.rsplit(".", 1)[-1].lower() if "." in name else ""
        dt_type = {"doc": "doc", "docx": "docx", "xls": "xls", "xlsx": "xlsx", "ppt": "ppt", "pptx": "pptx",
                   "zip": "zip", "pdf": "pdf", "rar": "rar", "7z": "7z", "txt": "txt"}.get(suffix, "file")
        media_id, err = await self._upload_media_v2(file_path, "file", 20 * 1024 * 1024)
        if err:
            return SendResult(success=False, error=err)
        return await self._send_file_message_v2(
            chat_id, "sampleFile",
            {"mediaId": media_id, "fileName": name, "fileType": dt_type},
            caption,
        )
'''

MEDIA_NEW += '''
    async def _openapi_target_v2(self, chat_id: str):
        """hermes-dingtalk-media-upload: (is_group, robot_code, recipient)，与 _send_via_robot_openapi 同口径。

        重启 / cron 上下文读 fork 的 contact cache（state/dingtalk_contacts.json，profile 感知）；钉钉 DM 的
        openConversationId 同样以 cid 开头，所以不能用 chat_id 前缀猜群聊。
        """
        message = self._message_contexts.get(chat_id)
        robot_code = (getattr(message, "robot_code", None) or self._robot_code) if message else self._robot_code
        if message is not None:
            is_group = str(getattr(message, "conversation_type", "1")) == "2"
            recipient = getattr(message, "sender_staff_id", "") or ""
        else:
            contact: dict = {}
            try:
                from hermes_constants import get_hermes_home
                contacts_path = get_hermes_home() / "state" / "dingtalk_contacts.json"
                contact = (json.loads(contacts_path.read_text(encoding="utf-8")).get(chat_id) or {})
            except Exception:
                contact = {}
            is_group = bool(contact.get("is_group", str(chat_id).startswith("cid")))
            recipient = contact.get("staff_id", "") or ""
        return is_group, robot_code, recipient
'''

MEDIA_NEW += '''
    async def _upload_media_v2(self, local_path: str, media_type: str, max_bytes: int):
        """hermes-dingtalk-media-upload: v1.0 messageFiles/upload -> mediaId（与 _get_access_token 同代 token）。"""
        import os
        try:
            name = os.path.basename(local_path)
            size = os.path.getsize(local_path)
        except OSError as e:
            return None, f"Media file not readable: {e}"
        if size > max_bytes:
            return None, f"File too large for DingTalk {media_type} upload: {size} bytes (limit {max_bytes})"
        token = await self._get_access_token()
        if not token:
            return None, "Failed to obtain access token for media upload"
        url = "https://oapi.dingtalk.com/media/upload"
        params = {"access_token": token, "type": media_type}
        try:
            with open(local_path, "rb") as fh:
                files = {"media": (name, fh, "application/octet-stream")}
                resp = await self._http_client.post(url, params=params, files=files, timeout=120.0)
            if resp.status_code < 300:
                payload = resp.json()
                media_id = payload.get("media_id") or payload.get("mediaId")
                if payload.get("errcode", 0) == 0 and media_id:
                    logger.info("[%s] media/upload ok: %s -> %s", self.name, name, media_id)
                    return str(media_id), None
                return None, f"Upload rejected: {str(payload)[:200]}"
            logger.warning("[%s] media/upload failed HTTP %d: %s", self.name, resp.status_code, resp.text[:300])
            return None, f"HTTP {resp.status_code}: {resp.text[:200]}"
        except Exception as e:
            logger.error("[%s] media upload error: %s", self.name, e)
            return None, f"Media upload error: {e}"
'''

MEDIA_NEW += '''
    async def _send_file_message_v2(self, chat_id: str, msg_key: str, msg_param: dict, caption: Optional[str] = None) -> SendResult:
        """hermes-dingtalk-media-upload: 群 -> groupMessages/send；DM -> oToMessages/batchSend（需 staff_id）。"""
        is_group, robot_code, recipient = await self._openapi_target_v2(chat_id)
        if not is_group and not recipient:
            return SendResult(success=False, error=(
                "No sender_staff_id on record for this DM — DingTalk OpenAPI cannot proactively "
                "start a chat; wait for the user to message the bot once"))
        token = await self._get_access_token()
        if not token:
            return SendResult(success=False, error="Failed to obtain access token")
        body = {"robotCode": robot_code, "msgKey": msg_key,
                "msgParam": json.dumps(msg_param, ensure_ascii=False)}
        url = "https://api.dingtalk.com/v1.0/robot/groupMessages/send"
        if is_group:
            body["openConversationId"] = chat_id
        else:
            url = "https://api.dingtalk.com/v1.0/robot/oToMessages/batchSend"
            body["userIds"] = [recipient]
        headers = {"x-acs-dingtalk-access-token": token, "Content-Type": "application/json"}
        try:
            resp = await self._http_client.post(url, json=body, headers=headers, timeout=20.0)
            if resp.status_code < 300:
                logger.info("[%s] OpenAPI %s sent (%s)", self.name, msg_key, "group" if is_group else "dm")
                if caption:
                    await self.send(chat_id=chat_id, content=caption)
                return SendResult(success=True, message_id=uuid.uuid4().hex[:12])
            logger.warning("[%s] OpenAPI %s failed HTTP %d: %s", self.name, msg_key, resp.status_code, resp.text[:300])
            return SendResult(success=False, error=f"HTTP {resp.status_code}: {resp.text[:200]}")
        except Exception as e:
            logger.error("[%s] OpenAPI %s error: %s", self.name, msg_key, e)
            return SendResult(success=False, error=str(e))
'''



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
    """幂等地打两段补丁：文本主动投递（MARKER）+ 本地媒体上传（MEDIA_MARKER）。"""
    text = path.read_text(encoding="utf-8")
    results: list[str] = []
    changed = False

    # 1) 文本：没有 session_webhook 时走机器人 OpenAPI（cron / home 主动投递）
    if MARKER in text:
        results.append("text: already applied")
    elif OLD_BLOCK not in text:
        results.append("text: SKIP（未找到 session_webhook 早退块，上游可能已改结构）")
    elif ANCHOR not in text:
        results.append("text: SKIP（未找到 send_typing 锚点，上游可能已改结构）")
    else:
        text = text.replace(OLD_BLOCK, NEW_BLOCK, 1).replace(ANCHOR, METHOD + ANCHOR, 1)
        changed = True
        results.append("text: applied")

    # 2) 媒体：本地图片/文件 -> media/upload -> sampleImageMsg / sampleFile
    if MEDIA_MARKER in text:
        results.append("media: already applied")
    elif MEDIA_OLD not in text:
        results.append("media: SKIP（未找到 send_document/send_image_file 硬失败块，上游可能已改结构）")
    else:
        text = text.replace(MEDIA_OLD, MEDIA_NEW, 1)
        changed = True
        results.append("media: applied")

    if changed:
        backup = path.with_suffix(path.suffix + ".pre-openapi-fallback")
        if not backup.exists():
            shutil.copy2(path, backup)
        path.write_text(text, encoding="utf-8")
        return f"{'; '.join(results)} (backup: {backup.name})"
    return "; ".join(results)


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
    return 0 if "SKIP" not in result else 2


if __name__ == "__main__":
    sys.exit(main())
