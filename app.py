#!/usr/bin/env python3
"""Telegram bot that turns an Amazon product link into a tagged affiliate link.

Standard library only, so it deploys anywhere without dependencies.

    python app.py            # webhook server on $PORT
    python app.py --poll     # long polling, for local testing

Environment:
    BOT_TOKEN                 from BotFather (required to talk to Telegram)
    AFFILIATE_TAG             Associates tag, e.g. gerges-21 (required to build links)
    MARKETPLACE               storefront to build links on (default amazon.eg)
    KEEP_SOURCE_MARKETPLACE   "1" to keep the link's own storefront instead
    TELEGRAM_WEBHOOK_SECRET   checked against Telegram's secret header
    ALLOWED_CHAT_IDS          comma separated chat ids; empty means anyone
    MAX_LINKS                 links handled per message (default 5)
    PORT                      webhook port (default 8080)
    TELEGRAM_API_BASE         override the Telegram API host (tests only)
    SYNC_UPDATES              "1" handles updates before answering (tests only)
"""

from __future__ import annotations

import json
import logging
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import affiliate
import messages as msg

log = logging.getLogger("affiliate-bot")

CAPTION_LIMIT = 1024
PHOTO_TTL_SECONDS = 900


class TelegramError(Exception):
    """Telegram refused a call, or the network failed."""


class Config:
    def __init__(
        self,
        bot_token: str = "",
        tag: str = "",
        marketplace: str = "amazon.eg",
        keep_source_marketplace: bool = False,
        webhook_secret: str = "",
        allowed_chats=None,
        max_links: int = 5,
        api_base: str = "https://api.telegram.org",
        sync_updates: bool = False,
        port: int = 8080,
        public_url: str = "",
    ):
        self.bot_token = bot_token
        self.tag = tag
        self.marketplace = marketplace
        self.keep_source_marketplace = keep_source_marketplace
        self.webhook_secret = webhook_secret
        self.allowed_chats = set(allowed_chats or [])
        self.max_links = max_links
        self.api_base = api_base.rstrip("/")
        self.sync_updates = sync_updates
        self.port = port
        self.public_url = public_url.rstrip("/")

    @classmethod
    def from_env(cls) -> "Config":
        allowed = set()
        for chunk in os.environ.get("ALLOWED_CHAT_IDS", "").replace(";", ",").split(","):
            chunk = chunk.strip()
            if not chunk:
                continue
            try:
                allowed.add(int(chunk))
            except ValueError:
                log.warning("ignoring non-numeric ALLOWED_CHAT_IDS entry: %r", chunk)
        try:
            max_links = int(os.environ.get("MAX_LINKS", "5"))
        except ValueError:
            max_links = 5
        try:
            port = int(os.environ.get("PORT", "8080"))
        except ValueError:
            port = 8080
        return cls(
            bot_token=os.environ.get("BOT_TOKEN", "").strip(),
            tag=os.environ.get("AFFILIATE_TAG", "").strip(),
            marketplace=os.environ.get("MARKETPLACE", "amazon.eg").strip().lower(),
            keep_source_marketplace=os.environ.get("KEEP_SOURCE_MARKETPLACE", "").strip()
            in ("1", "true", "yes"),
            webhook_secret=os.environ.get("TELEGRAM_WEBHOOK_SECRET", "").strip(),
            allowed_chats=allowed,
            max_links=max(1, max_links),
            api_base=os.environ.get("TELEGRAM_API_BASE", "https://api.telegram.org"),
            sync_updates=os.environ.get("SYNC_UPDATES", "").strip() in ("1", "true", "yes"),
            port=port,
            # Render sets RENDER_EXTERNAL_URL for the service, so a deploy can
            # register its own webhook without anyone copying the URL around.
            public_url=(
                os.environ.get("PUBLIC_URL", "").strip()
                or os.environ.get("RENDER_EXTERNAL_URL", "").strip()
            ),
        )


_CFG = None
_CFG_LOCK = threading.Lock()


def get_config() -> Config:
    global _CFG
    with _CFG_LOCK:
        if _CFG is None:
            _CFG = Config.from_env()
        return _CFG


def set_config(cfg: Config) -> None:
    global _CFG
    with _CFG_LOCK:
        _CFG = cfg


def reset_config() -> None:
    global _CFG
    with _CFG_LOCK:
        _CFG = None


# ---------------------------------------------------------------- Telegram API


def api_call(method: str, params: dict) -> dict:
    cfg = get_config()
    if not cfg.bot_token:
        raise TelegramError("BOT_TOKEN is not set")
    url = "{}/bot{}/{}".format(cfg.api_base, cfg.bot_token, method)
    body = json.dumps(params).encode("utf-8")
    request = urllib.request.Request(
        url, data=body, headers={"Content-Type": "application/json"}, method="POST"
    )
    try:
        with urllib.request.urlopen(request, timeout=25) as response:
            payload = json.loads(response.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as err:
        detail = err.read().decode("utf-8", "replace")[:400]
        raise TelegramError("{} failed: HTTP {} {}".format(method, err.code, detail)) from None
    except (urllib.error.URLError, TimeoutError, OSError) as err:
        raise TelegramError("{} failed: {}".format(method, err)) from None
    if not payload.get("ok"):
        raise TelegramError(
            "{} refused: {}".format(method, payload.get("description", "unknown error"))
        )
    return payload.get("result") or {}


def send_message(chat_id: int, text: str) -> None:
    api_call(
        "sendMessage",
        {"chat_id": chat_id, "text": text, "disable_web_page_preview": True},
    )


def send_reply(chat_id: int, text: str, media=None) -> None:
    """Send text, with the user's photo attached when there is one.

    If the photo cannot be re-sent (a forwarded file the bot may not reuse, for
    example), the link still goes out on its own rather than being lost.
    """
    if not media:
        send_message(chat_id, text)
        return
    method = "sendPhoto" if media["kind"] == "photo" else "sendDocument"
    field = "photo" if media["kind"] == "photo" else "document"
    try:
        if len(text) <= CAPTION_LIMIT:
            api_call(method, {"chat_id": chat_id, field: media["file_id"], "caption": text})
            return
        api_call(method, {"chat_id": chat_id, field: media["file_id"], "caption": msg.PHOTO_FOLLOWUP})
    except TelegramError as err:
        log.warning("could not attach the photo (%s); sending the link alone", err)
    send_message(chat_id, text)


# ------------------------------------------------------------------- messaging


_PHOTO_CACHE = {}
_PHOTO_LOCK = threading.Lock()


def remember_photo(chat_id: int, media: dict) -> None:
    with _PHOTO_LOCK:
        _PHOTO_CACHE[chat_id] = (media, time.time())


def take_photo(chat_id: int):
    with _PHOTO_LOCK:
        entry = _PHOTO_CACHE.pop(chat_id, None)
    if not entry:
        return None
    media, saved_at = entry
    if time.time() - saved_at > PHOTO_TTL_SECONDS:
        return None
    return media


def pick_media(message: dict):
    """Return {"kind": "photo"|"document", "file_id": ...} when the message carries an image."""
    photos = message.get("photo") or []
    if photos:
        largest = max(photos, key=lambda p: (p.get("width", 0) * p.get("height", 0), p.get("file_size", 0)))
        return {"kind": "photo", "file_id": largest["file_id"]}
    document = message.get("document")
    if document and str(document.get("mime_type", "")).startswith("image/"):
        return {"kind": "document", "file_id": document["file_id"]}
    return None


def build_reply_text(results, cfg: Config) -> str:
    good = [r for r in results if r.ok]
    bad = [r for r in results if not r.ok]

    if not good:
        first = bad[0]
        template = msg.REASON_TEXT.get(first.reason, msg.BAD_URL)
        return template.format(host=first.host or "?")

    lines = [msg.DONE_ONE if len(good) == 1 else msg.DONE_MANY, ""]
    for index, result in enumerate(good, 1):
        if len(good) == 1:
            lines.append(result.url)
        else:
            lines.append("{}. {}".format(index, result.url))
        if result.converted:
            note = msg.CONVERTED.format(
                source=result.source_marketplace, target=result.final_marketplace
            )
            lines.append(("   " if len(good) > 1 else "") + note)

    if bad:
        lines.append("")
        lines.append(
            "سيبت {} لينك مش أمازون أو مش صفحة منتج.".format(len(bad))
        )
    return "\n".join(lines)


def handle_message(message: dict, cfg: Config) -> None:
    chat = message.get("chat") or {}
    chat_id = chat.get("id")
    if chat_id is None:
        return
    if cfg.allowed_chats and chat_id not in cfg.allowed_chats:
        log.info("ignoring message from chat %s (not in ALLOWED_CHAT_IDS)", chat_id)
        return

    text = (message.get("text") or message.get("caption") or "").strip()
    media = pick_media(message)
    command = text.split()[0].split("@")[0].lower() if text.startswith("/") else ""

    if command == "/start":
        send_message(chat_id, msg.START)
        return
    if command == "/help":
        send_message(chat_id, msg.HELP)
        return
    if command == "/tag":
        if cfg.tag:
            send_message(
                chat_id, msg.TAG_INFO.format(tag=cfg.tag, marketplace=cfg.marketplace)
            )
        else:
            send_message(chat_id, msg.TAG_INFO_MISSING)
        return
    if command == "/id":
        send_message(chat_id, msg.CHAT_ID.format(chat_id=chat_id))
        return

    urls = affiliate.extract_urls(text)
    if not urls:
        if media:
            remember_photo(chat_id, media)
            send_message(chat_id, msg.PHOTO_WITHOUT_LINK)
        else:
            send_message(chat_id, msg.NO_LINK)
        return

    if not cfg.tag:
        send_message(chat_id, msg.NO_TAG)
        return

    results = [
        affiliate.rewrite(
            url,
            cfg.tag,
            marketplace=cfg.marketplace,
            keep_source_marketplace=cfg.keep_source_marketplace,
        )
        for url in urls[: cfg.max_links]
    ]
    reply = build_reply_text(results, cfg)

    if media is None and any(r.ok for r in results):
        media = take_photo(chat_id)
    send_reply(chat_id, reply, media)


def handle_update(update: dict, cfg: Config = None) -> None:
    cfg = cfg or get_config()
    message = update.get("message") or update.get("edited_message") or {}
    if not message:
        return
    try:
        handle_message(message, cfg)
    except TelegramError as err:
        log.error("telegram error: %s", err)
    except Exception:  # keep the webhook alive whatever happens
        log.exception("unhandled error while processing update %s", update.get("update_id"))


# ----------------------------------------------------------------- web server


WEBHOOK_STATE = {"registered": None, "error": "", "at": None, "bot_username": ""}


def register_webhook(cfg: Config, attempts: int = 3) -> None:
    """Point Telegram at this service on startup, so a deploy needs no manual step."""
    if not (cfg.bot_token and cfg.public_url):
        WEBHOOK_STATE["registered"] = False
        WEBHOOK_STATE["error"] = "PUBLIC_URL or BOT_TOKEN is not set"
        return
    for attempt in range(1, attempts + 1):
        try:
            me = api_call("getMe", {})
            WEBHOOK_STATE["bot_username"] = me.get("username", "")
            params = {
                "url": cfg.public_url + "/telegram",
                "allowed_updates": ["message", "edited_message"],
                "drop_pending_updates": True,
            }
            if cfg.webhook_secret:
                params["secret_token"] = cfg.webhook_secret
            api_call("setWebhook", params)
            WEBHOOK_STATE.update(registered=True, error="", at=time.time())
            log.info("webhook registered at %s/telegram as @%s", cfg.public_url, WEBHOOK_STATE["bot_username"])
            return
        except TelegramError as err:
            WEBHOOK_STATE.update(registered=False, error=str(err), at=time.time())
            log.error("webhook registration attempt %s failed: %s", attempt, err)
            if attempt < attempts:
                time.sleep(5)


def status_payload(cfg: Config) -> dict:
    return {
        "status": "ok",
        "tag_configured": bool(cfg.tag),
        "marketplace": cfg.marketplace,
        "webhook_secret_set": bool(cfg.webhook_secret),
        "token_configured": bool(cfg.bot_token),
        "public_url": cfg.public_url,
        "bot_username": WEBHOOK_STATE["bot_username"],
        "webhook_registered": WEBHOOK_STATE["registered"],
        "webhook_error": WEBHOOK_STATE["error"],
    }


class WebhookHandler(BaseHTTPRequestHandler):
    server_version = "AffiliateBot/1.0"

    def _json(self, code: int, payload: dict) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        if self.path.rstrip("/") in ("", "/health"):
            self._json(200, status_payload(get_config()))
        else:
            self._json(404, {"status": "not found"})

    def do_POST(self):  # noqa: N802
        cfg = get_config()
        if self.path.rstrip("/") != "/telegram":
            self._json(404, {"status": "not found"})
            return
        if cfg.webhook_secret:
            header = self.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
            if header != cfg.webhook_secret:
                self._json(401, {"status": "unauthorized"})
                return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        raw = self.rfile.read(length) if length else b""
        try:
            update = json.loads(raw.decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._json(400, {"status": "bad request"})
            return

        if cfg.sync_updates:
            handle_update(update, cfg)
        else:
            threading.Thread(target=handle_update, args=(update, cfg), daemon=True).start()
        self._json(200, {"ok": True})

    def log_message(self, fmt, *args):
        log.debug("%s - %s", self.address_string(), fmt % args)


def serve(cfg: Config) -> None:
    server = ThreadingHTTPServer(("0.0.0.0", cfg.port), WebhookHandler)
    log.info(
        "listening on :%s | tag=%s | marketplace=%s",
        cfg.port,
        "set" if cfg.tag else "MISSING",
        cfg.marketplace,
    )
    if cfg.public_url:
        threading.Thread(target=register_webhook, args=(cfg,), daemon=True).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def run_polling(cfg: Config) -> None:
    log.info("polling for updates (tag=%s)", "set" if cfg.tag else "MISSING")
    offset = 0
    while True:
        try:
            updates = api_call(
                "getUpdates",
                {"offset": offset, "timeout": 30, "allowed_updates": ["message", "edited_message"]},
            )
        except TelegramError as err:
            log.error("getUpdates failed: %s", err)
            time.sleep(3)
            continue
        if isinstance(updates, list):
            for update in updates:
                offset = max(offset, int(update.get("update_id", 0)) + 1)
                handle_update(update, cfg)


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(message)s",
    )
    cfg = get_config()
    if not cfg.bot_token:
        log.warning("BOT_TOKEN is not set; Telegram calls will fail until it is")
    if not cfg.tag:
        log.warning("AFFILIATE_TAG is not set; the bot cannot build links yet")
    if "--poll" in argv:
        run_polling(cfg)
    else:
        serve(cfg)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
