#!/usr/bin/env python3
"""Offline test suite. No Telegram token, no Amazon access, no network needed.

    python selftest.py

Runs the link-rewriting rules, then drives the real webhook server against a
fake Telegram API and checks exactly what the bot would send.
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import affiliate
import app
import messages as msg
import posts

TAG = "gerges-21"
MARKET = "amazon.eg"

PASSED = []
FAILED = []


def check(name, condition, detail=""):
    if condition:
        PASSED.append(name)
        print("  ok   {}".format(name))
    else:
        FAILED.append((name, detail))
        print("  FAIL {} {}".format(name, detail))


# --------------------------------------------------------------- link rewriting


def test_link_rules():
    print("\n[1] link rewriting")
    cases = [
        # (input, expected asin, expected marketplace, expected reason)
        ("https://www.amazon.eg/dp/B0C1234XYZ?ref_=abc&th=1&psc=1", "B0C1234XYZ", "amazon.eg", ""),
        ("https://amazon.eg/gp/product/B08N5WRWNW/ref=ppx_yo?tag=old-21", "B08N5WRWNW", "amazon.eg", ""),
        ("amazon.com/dp/B08N5WRWNW", "B08N5WRWNW", "amazon.eg", ""),
        ("https://www.amazon.co.uk/Some-Product-Title/dp/B08N5WRWNW/ref=sr_1_1", "B08N5WRWNW", "amazon.eg", ""),
        ("https://www.amazon.eg/gp/aw/d/B08N5WRWNW/ref=mp_s_a_1_1", "B08N5WRWNW", "amazon.eg", ""),
        ("https://www.amazon.eg/-/en/dp/B08N5WRWNW", "B08N5WRWNW", "amazon.eg", ""),
        ("https://www.amazon.com/dp/0306406152", "0306406152", "amazon.eg", ""),
        ("https://www.amazon.eg/B0C1234XYZ", "B0C1234XYZ", "amazon.eg", ""),
        ("https://www.google.com/search?q=amazon+phone", "", "", "not_amazon"),
        ("https://www.amazon.eg/s?k=phone", "", "", "no_asin"),
        ("https://amazon.eg.evil.example/dp/B08N5WRWNW", "", "", "not_amazon"),
        ("https://amazon.eg@evil.example/dp/B08N5WRWNW", "", "", "not_amazon"),
        ("https://evil.example/?u=amazon.eg/dp/B08N5WRWNW", "", "", "not_amazon"),
        ("not a link at all", "", "", None),
    ]
    for raw, asin, market, reason in cases:
        result = affiliate.rewrite(raw, TAG, MARKET)
        if reason:
            check(
                "reject {!r} -> {}".format(raw, reason),
                (not result.ok) and result.reason == reason,
                "got ok={} reason={}".format(result.ok, result.reason),
            )
            continue
        if asin == "" and market == "":
            check("no link found in {!r}".format(raw), affiliate.extract_urls(raw) == [])
            continue
        expected = "https://www.{}/dp/{}?tag={}".format(market, asin, TAG)
        check(
            "rewrite {!r}".format(raw),
            result.ok and result.asin == asin and result.url == expected,
            "got ok={} asin={} url={}".format(result.ok, result.asin, result.url),
        )

    # tracking junk is dropped, only the tag survives
    result = affiliate.rewrite(
        "https://www.amazon.eg/dp/B08N5WRWNW/ref=sr_1_1?keywords=x&qid=1&sr=8-1&tag=someone-21",
        TAG,
        MARKET,
    )
    check("tracking params dropped", result.url == "https://www.amazon.eg/dp/B08N5WRWNW?tag=gerges-21", result.url)
    check("no foreign tag survives", "someone-21" not in result.url, result.url)

    # source marketplace kept when asked
    kept = affiliate.rewrite(
        "https://www.amazon.com/dp/B08N5WRWNW", TAG, MARKET, keep_source_marketplace=True
    )
    check("keep source marketplace", kept.url == "https://www.amazon.com/dp/B08N5WRWNW?tag=gerges-21", kept.url)
    converted = affiliate.rewrite("https://www.amazon.com/dp/B08N5WRWNW", TAG, MARKET)
    check("cross-marketplace link flagged", converted.ok and converted.converted, str(converted))

    # short links go through the resolver
    def fake_resolver(url):
        if "amzn.eu" in url:
            return "https://www.amazon.eg/dp/B08N5WRWNW/ref=xyz?tag=old-21"
        raise affiliate.ShortLinkError("nope")

    short = affiliate.rewrite("https://amzn.eu/d/abc123", TAG, MARKET, resolver=fake_resolver)
    check(
        "short amzn.eu link resolved",
        short.ok and short.url == "https://www.amazon.eg/dp/B08N5WRWNW?tag=gerges-21",
        str(short),
    )
    broken = affiliate.rewrite("https://a.co/d/broken", TAG, MARKET, resolver=fake_resolver)
    check("dead short link explained", (not broken.ok) and broken.reason == "short_unresolved", str(broken))

    # a short link that redirects somewhere that is not Amazon
    def offsite(url):
        return "https://example.com/landing"

    offsite_result = affiliate.rewrite("https://amzn.to/xyz", TAG, MARKET, resolver=offsite)
    check("short link off Amazon rejected", (not offsite_result.ok) and offsite_result.reason == "not_amazon", str(offsite_result))

    # a short link that lands on a storefront page instead of a product
    def to_home(url):
        return "https://www.amazon.com/"

    home = affiliate.rewrite("https://amzn.to/expired", TAG, MARKET, resolver=to_home)
    check(
        "expired short link asks for the full link",
        (not home.ok) and home.reason == "short_unresolved",
        str(home),
    )

    # extraction from a real-looking message
    text = "شوف المنتج ده https://www.amazon.eg/dp/B08N5WRWNW?th=1 ، وبعدين ده https://a.co/d/zzz"
    urls = affiliate.extract_urls(text)
    check("two links pulled from Arabic text", len(urls) == 2, str(urls))
    check("trailing Arabic comma stripped", urls[0].endswith("B08N5WRWNW?th=1"), urls[0])

    # tag validation
    check("valid tag accepted", affiliate.valid_tag("gerges-21") and affiliate.valid_tag("name0b-21"))
    check("bad tag rejected", not affiliate.valid_tag("has space") and not affiliate.valid_tag(""))


# ------------------------------------------------------------- fake Telegram


class FakeTelegram:
    def __init__(self):
        self.calls = []
        self.lock = threading.Lock()
        self.fail_next = False
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length)
                method = self.path.rsplit("/", 1)[-1]
                try:
                    params = json.loads(raw.decode("utf-8") or "{}")
                except json.JSONDecodeError:
                    params = {}
                with outer.lock:
                    outer.calls.append({"method": method, "params": params})
                    failing = outer.fail_next
                    outer.fail_next = False
                    if params.get("photo") == "BAD" or params.get("document") == "BAD":
                        failing = True
                    if method == "answerCallbackQuery" and params.get("callback_query_id") == "cb-stale":
                        failing = True
                if method == "getMe":
                    result = {"id": 9147027494, "is_bot": True, "username": "AffiliateTestBot"}
                else:
                    result = {"message_id": len(outer.calls)}
                body = json.dumps(
                    {"ok": False, "description": "Bad Request: chat not found"}
                    if failing
                    else {"ok": True, "result": result}
                ).encode()
                self.send_response(400 if failing else 200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def reset(self):
        with self.lock:
            self.calls.clear()

    def snapshot(self):
        with self.lock:
            return list(self.calls)

    def stop(self):
        self.server.shutdown()


def start_app(port_holder):
    handler = app.WebhookHandler
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port_holder.append(server.server_address[1])
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def post_update(port, update, secret="s3cret"):
    body = json.dumps(update).encode()
    request = urllib.request.Request(
        "http://127.0.0.1:{}/telegram".format(port),
        data=body,
        headers={"Content-Type": "application/json", "X-Telegram-Bot-Api-Secret-Token": secret},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, json.loads(response.read().decode() or "{}")
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read().decode() or "{}")


def text_update(text, chat_id=555, message_id=1):
    return {
        "update_id": message_id,
        "message": {
            "message_id": message_id,
            "chat": {"id": chat_id, "type": "private"},
            "date": int(time.time()),
            "text": text,
        },
    }


def photo_update(caption, chat_id=555, message_id=2, file_id="PHOTO123"):
    message = {
        "message_id": message_id,
        "chat": {"id": chat_id, "type": "private"},
        "date": int(time.time()),
        "photo": [
            {"file_id": "SMALL", "width": 90, "height": 90, "file_size": 1000},
            {"file_id": file_id, "width": 800, "height": 800, "file_size": 90000},
        ],
    }
    if caption:
        message["caption"] = caption
    return {"update_id": message_id, "message": message}


def callback_update(data, chat_id, user_id, message_id):
    return {
        "update_id": message_id + 100000,
        "callback_query": {
            "id": "cb-" + str(message_id),
            "from": {"id": user_id, "is_bot": False, "first_name": "Owner"},
            "message": {
                "message_id": message_id,
                "chat": {"id": chat_id, "type": "private"},
                "date": int(time.time()),
                "text": "preview",
            },
            "chat_instance": "1",
            "data": data,
        },
    }


def test_end_to_end():
    print("\n[2] webhook end to end, against a fake Telegram API")
    fake = FakeTelegram()
    port_holder = []
    server = start_app(port_holder)
    port = port_holder[0]

    os.environ["BOT_TOKEN"] = "123456:TEST-TOKEN"
    os.environ["AFFILIATE_TAG"] = TAG
    os.environ["MARKETPLACE"] = MARKET
    os.environ["TELEGRAM_WEBHOOK_SECRET"] = "s3cret"
    os.environ["TELEGRAM_API_BASE"] = "http://127.0.0.1:{}".format(fake.port)
    os.environ["SYNC_UPDATES"] = "1"
    app.reset_config()

    # health
    with urllib.request.urlopen("http://127.0.0.1:{}/".format(port), timeout=5) as response:
        health = json.loads(response.read().decode())
    check("health reports the tag as configured", health.get("tag_configured") is True, str(health))
    check("health does not leak the token", "TEST-TOKEN" not in json.dumps(health), str(health))

    # /start
    fake.reset()
    status, _ = post_update(port, text_update("/start"))
    calls = fake.snapshot()
    check("/start answered with 200", status == 200, str(status))
    check("/start sends the welcome", len(calls) == 1 and calls[0]["method"] == "sendMessage", str(calls))
    check("/start text is the welcome", "أمازون" in calls[0]["params"].get("text", ""), str(calls[:1]))

    # a product link with junk
    fake.reset()
    post_update(
        port,
        text_update(
            "https://www.amazon.eg/Some-Title/dp/B08N5WRWNW/ref=sr_1_1?keywords=phone&qid=17&sr=8-1&tag=other-21"
        ),
    )
    calls = fake.snapshot()
    body = calls[0]["params"].get("text", "") if calls else ""
    check("link reply is one message", len(calls) == 1 and calls[0]["method"] == "sendMessage", str(calls))
    check(
        "reply carries the clean tagged link",
        "https://www.amazon.eg/dp/B08N5WRWNW?tag=gerges-21" in body,
        body,
    )
    check("reply drops the old tag and tracking", "other-21" not in body and "qid=17" not in body, body)
    check("link preview is disabled", calls[0]["params"].get("disable_web_page_preview") is True, str(calls[:1]))

    # photo + link in one message
    fake.reset()
    post_update(
        port,
        photo_update("المنتج ده https://www.amazon.eg/dp/B08N5WRWNW?th=1"),
    )
    calls = fake.snapshot()
    check("photo reply uses sendPhoto", len(calls) == 1 and calls[0]["method"] == "sendPhoto", str(calls))
    if calls:
        params = calls[0]["params"]
        check("photo is the one he sent", params.get("photo") == "PHOTO123", str(params))
        check(
            "caption holds the tagged link",
            "https://www.amazon.eg/dp/B08N5WRWNW?tag=gerges-21" in params.get("caption", ""),
            str(params),
        )

    # photo first, link second
    fake.reset()
    post_update(port, photo_update(None, message_id=10, file_id="PHOTO999"))
    post_update(port, text_update("https://www.amazon.eg/dp/B0C1234XYZ", message_id=11))
    calls = fake.snapshot()
    check("photo-then-link asks for the link", calls and calls[0]["method"] == "sendMessage", str(calls))
    check("photo-then-link still returns the photo", len(calls) == 2 and calls[1]["method"] == "sendPhoto", str(calls))
    if len(calls) == 2:
        check("cached photo is reused", calls[1]["params"].get("photo") == "PHOTO999", str(calls[1]))

    # a link that is not Amazon
    fake.reset()
    post_update(port, text_update("https://www.google.com/search?q=amazon"))
    calls = fake.snapshot()
    body = calls[0]["params"].get("text", "") if calls else ""
    check("non-Amazon link rejected", "مش أمازون" in body, body)
    check("rejection names the domain", "google.com" in body, body)

    # an Amazon page that is not a product
    fake.reset()
    post_update(port, text_update("https://www.amazon.eg/s?k=phone"))
    body = fake.snapshot()[0]["params"].get("text", "")
    check("non-product Amazon page explained", "ASIN" in body, body)

    # message with no link
    fake.reset()
    post_update(port, text_update("ابعتلي اللينك"))
    body = fake.snapshot()[0]["params"].get("text", "")
    check("text without a link gets guidance", body == msg.NO_LINK, body)

    # short link, resolved through a stub
    fake.reset()
    original_resolver = affiliate.resolve_short_url
    affiliate.resolve_short_url = lambda url: "https://www.amazon.eg/dp/B08N5WRWNW/ref=abc"
    try:
        post_update(port, text_update("https://amzn.eu/d/abc123"))
    finally:
        affiliate.resolve_short_url = original_resolver
    body = fake.snapshot()[0]["params"].get("text", "")
    check(
        "short link resolved to a tagged product link",
        "https://www.amazon.eg/dp/B08N5WRWNW?tag=gerges-21" in body,
        body,
    )

    # two links in one message
    fake.reset()
    post_update(
        port,
        text_update("https://www.amazon.eg/dp/B08N5WRWNW and https://www.amazon.com/dp/B0C1234XYZ"),
    )
    body = fake.snapshot()[0]["params"].get("text", "")
    check("both links returned", body.count("?tag=gerges-21") == 2, body)
    check("cross-marketplace link flagged in reply", "amazon.com" in body, body)

    # wrong secret is refused and nothing is sent
    fake.reset()
    status, _ = post_update(port, text_update("/start"), secret="wrong")
    check("wrong webhook secret rejected", status == 401, str(status))
    check("wrong secret sends nothing", fake.snapshot() == [], str(fake.snapshot()))

    # Telegram refusing a send does not break the server
    fake.reset()
    fake.fail_next = True
    status, _ = post_update(port, text_update("/start", message_id=77))
    check("Telegram error handled without a crash", status == 200, str(status))
    status, _ = post_update(port, text_update("/start", message_id=78))
    check("server still answers after a Telegram error", status == 200, str(status))

    # a chat that is not allowed is ignored
    fake.reset()
    app.get_config().allowed_chats = {999}
    post_update(port, text_update("/start", chat_id=555, message_id=90))
    check("unknown chat ignored", fake.snapshot() == [], str(fake.snapshot()))
    app.get_config().allowed_chats = set()

    # no tag configured
    fake.reset()
    app.get_config().tag = ""
    post_update(port, text_update("https://www.amazon.eg/dp/B08N5WRWNW", message_id=91))
    body = fake.snapshot()[0]["params"].get("text", "")
    check("missing tag is reported, not guessed", body == msg.NO_TAG, body)
    app.get_config().tag = TAG

    # a very long reply splits from the photo caption
    fake.reset()
    long_text = "\n".join(["https://www.amazon.eg/dp/B08N5WRWNW?tag=gerges-21"] * 40)
    app.send_reply(555, long_text, {"kind": "photo", "file_id": "PHOTO777"})
    calls = fake.snapshot()
    check("long caption splits into photo plus message", len(calls) == 2 and calls[0]["method"] == "sendPhoto" and calls[1]["method"] == "sendMessage", str([c["method"] for c in calls]))
    if len(calls) == 2:
        check("split caption is short", len(calls[0]["params"].get("caption", "")) <= 1024, str(len(calls[0]["params"].get("caption", ""))))

    # a photo Telegram will not let the bot reuse: the link must still arrive
    fake.reset()
    app.send_reply(555, "https://www.amazon.eg/dp/B08N5WRWNW?tag=gerges-21", {"kind": "photo", "file_id": "BAD"})
    calls = fake.snapshot()
    check(
        "failed photo falls back to a text message",
        len(calls) == 2 and calls[-1]["method"] == "sendMessage",
        str(calls),
    )
    if calls:
        check("fallback still carries the link", "gerges-21" in calls[-1]["params"].get("text", ""), str(calls))

    # startup self-registration of the webhook
    fake.reset()
    app.WEBHOOK_STATE.update(registered=None, error="", at=None, bot_username="")
    reg_cfg = app.get_config()
    reg_cfg.public_url = "https://amazon-affiliate-bot.onrender.com"
    app.register_webhook(reg_cfg)
    calls = fake.snapshot()
    methods = [c["method"] for c in calls]
    check("startup calls getMe and setWebhook", methods == ["getMe", "setWebhook"], str(methods))
    if len(calls) == 2:
        params = calls[1]["params"]
        check("webhook points at /telegram", params.get("url") == "https://amazon-affiliate-bot.onrender.com/telegram", str(params))
        check("webhook carries the secret", params.get("secret_token") == "s3cret", str(params))
    check("registration state recorded", app.WEBHOOK_STATE["registered"] is True, str(app.WEBHOOK_STATE))
    check("bot username cached", app.WEBHOOK_STATE["bot_username"] == "AffiliateTestBot", str(app.WEBHOOK_STATE))
    health = app.status_payload(app.get_config())
    check("health reports the webhook as registered", health.get("webhook_registered") is True, str(health))
    check("health shows the bot username", health.get("bot_username") == "AffiliateTestBot", str(health))

    # a wrong token shows up as a registration failure, not a silent success
    fake.reset()
    fake.fail_next = False
    app.WEBHOOK_STATE.update(registered=None, error="", at=None)
    bad_cfg = app.get_config()
    bad_cfg.bot_token = ""
    app.register_webhook(bad_cfg)
    check("missing token reports webhook not registered", app.WEBHOOK_STATE["registered"] is False, str(app.WEBHOOK_STATE))
    bad_cfg.bot_token = "123456:TEST-TOKEN"

    # /tag and /id
    fake.reset()
    post_update(port, text_update("/tag"))
    post_update(port, text_update("/id"))
    calls = fake.snapshot()
    check("/tag shows the tag", "gerges-21" in calls[0]["params"].get("text", ""), str(calls[:1]))
    check("/id shows the chat id", "555" in calls[1]["params"].get("text", ""), str(calls[1:2]))

    test_post_flow(fake, port)

    server.shutdown()
    fake.stop()


def test_post_flow(fake, port):
    print("\n[3] channel post flow")
    cfg = app.get_config()
    owner = 556
    cfg.owner_chat_id = owner
    cfg.channel = "@Adipo_Store"
    cfg.disclosure = posts.DEFAULT_DISCLOSURE
    cfg.dry_run = False

    link = "https://www.amazon.eg/Some-Title/dp/B08N5WRWNW/ref=x?qid=1&th=1"
    name = "سماعات سوني بلوتوث WH-1000XM4"
    tagged = "https://www.amazon.eg/dp/B08N5WRWNW?tag=gerges-21"

    fake.reset()
    post_update(port, text_update(name + "\n" + link, chat_id=owner, message_id=201))
    calls = fake.snapshot()
    check("preview is one message", len(calls) == 1 and calls[0]["method"] == "sendMessage", str(calls))
    preview = calls[0]["params"] if calls else {}
    body = preview.get("text", "")
    check("preview keeps the name exactly", name in body, body)
    check("preview carries the tagged link", tagged in body, body)
    check("preview carries the disclosure", posts.DEFAULT_DISCLOSURE in body, body)
    check("preview has no price talk", "جنيه" not in body and "%" not in body, body)
    markup = preview.get("reply_markup", {}).get("inline_keyboard", [[]])[0]
    check("two buttons under the preview", len(markup) == 2, str(markup))
    check("buttons are publish and edit", [b["text"] for b in markup] == ["انشر", "عدّل"], str(markup))
    draft_id = markup[0]["callback_data"].split(":", 1)[1] if markup else ""

    fake.reset()
    post_update(port, callback_update("pub:" + draft_id, owner, owner, 201))
    calls = fake.snapshot()
    methods = [c["method"] for c in calls]
    channel_calls = [c for c in calls if c["params"].get("chat_id") == "@Adipo_Store"]
    check("publish answers the callback", "answerCallbackQuery" in methods, str(methods))
    check("publish posts to the channel", len(channel_calls) == 1, str(methods))
    if channel_calls:
        published = channel_calls[0]["params"]["text"]
        check("published text equals the preview", published == body, published)
        check("published text has the disclosure", posts.DEFAULT_DISCLOSURE in published, published)
        ok, what, match = posts.check_text(
            published.replace(posts.DEFAULT_DISCLOSURE, "").replace(tagged, "")
        )
        check("published text has nothing forbidden", ok, "{} {}".format(what, match))
    edits = [c for c in calls if c["method"] == "editMessageText"]
    check("preview is marked as published", len(edits) == 1, str(methods))
    if edits:
        text = edits[0]["params"]["text"]
        check("confirmation carries the post id", "رقم البوست" in text, text)
        check("confirmation carries the post link", "t.me/Adipo_Store/" in text, text)
        check(
            "buttons are removed after publishing",
            edits[0]["params"]["reply_markup"] == {"inline_keyboard": []},
            str(edits[0]["params"]),
        )

    fake.reset()
    post_update(port, callback_update("pub:" + draft_id, owner, owner, 201))
    calls = fake.snapshot()
    check(
        "used draft cannot publish twice",
        not any(c["params"].get("chat_id") == "@Adipo_Store" for c in calls),
        str([c["method"] for c in calls]),
    )

    fake.reset()
    post_update(port, text_update(link, chat_id=owner, message_id=202))
    body = fake.snapshot()[0]["params"]["text"]
    check("missing name is asked for", body == msg.ASK_NAME, body)
    check("nothing was invented", "WH-" not in body and "سوني" not in body, body)
    fake.reset()
    post_update(port, text_update("لابتوب لينوفو ThinkPad E14", chat_id=owner, message_id=203))
    calls = fake.snapshot()
    check("name after the question gives a preview", len(calls) == 1 and calls[0]["method"] == "sendMessage", str(calls))
    body2 = calls[0]["params"]["text"] if calls else ""
    check("preview uses the name he sent", "لابتوب لينوفو ThinkPad E14" in body2, body2)
    check("preview reuses the pending link", tagged in body2, body2)

    for bad_name, label in [
        ("سماعة سوني 4500 جنيه", "price"),
        ("خصم 30% على اللابتوب", "percent"),
        ("لابتوب بدل ما كان غالي", "discount"),
        ("آخر قطعة متاحة", "urgency"),
    ]:
        fake.reset()
        post_update(port, text_update(bad_name + "\n" + link, chat_id=owner, message_id=210))
        calls = fake.snapshot()
        body3 = calls[0]["params"]["text"] if calls else ""
        check(
            "refuses a " + label + " in the name",
            len(calls) == 1 and "الاسم فيه" in body3 and "reply_markup" not in (calls[0]["params"] if calls else {}),
            body3,
        )

    fake.reset()
    post_update(port, text_update(name + "\n" + link, chat_id=owner, message_id=220))
    markup = fake.snapshot()[0]["params"]["reply_markup"]["inline_keyboard"][0]
    edit_id = markup[1]["callback_data"].split(":", 1)[1]
    fake.reset()
    post_update(port, callback_update("edit:" + edit_id, owner, owner, 220))
    calls = fake.snapshot()
    check(
        "edit asks for the corrected name",
        any(c["params"].get("text") == msg.EDIT_ASK for c in calls),
        str([c["method"] for c in calls]),
    )
    fake.reset()
    post_update(port, text_update("سماعات سوني WH-1000XM4 أصلية", chat_id=owner, message_id=221))
    calls = fake.snapshot()
    body4 = calls[0]["params"]["text"] if calls else ""
    check("corrected name produces a new preview", "أصلية" in body4 and tagged in body4, body4)
    check("new preview keeps the buttons", "reply_markup" in (calls[0]["params"] if calls else {}), str(calls))

    fake.reset()
    post_update(port, text_update(name + "\n" + link, chat_id=owner, message_id=230))
    markup = fake.snapshot()[0]["params"]["reply_markup"]["inline_keyboard"][0]
    draft_id2 = markup[0]["callback_data"].split(":", 1)[1]
    fake.reset()
    post_update(port, callback_update("pub:" + draft_id2, 999, 999, 230))
    calls = fake.snapshot()
    check(
        "a stranger cannot publish",
        not any(c["params"].get("chat_id") == "@Adipo_Store" for c in calls),
        str([c["method"] for c in calls]),
    )
    answers = [c for c in calls if c["method"] == "answerCallbackQuery"]
    check("the stranger is told why", bool(answers) and answers[0]["params"].get("text") == msg.NOT_OWNER, str(answers))

    fake.reset()
    post_update(port, callback_update("pub:doesnotexist", owner, owner, 240))
    calls = fake.snapshot()
    answers = [c for c in calls if c["method"] == "answerCallbackQuery"]
    check("stale draft is reported", bool(answers) and answers[0]["params"].get("text") == msg.DRAFT_GONE, str(answers))
    check(
        "stale draft posts nothing",
        not any(c["params"].get("chat_id") == "@Adipo_Store" for c in calls),
        str([c["method"] for c in calls]),
    )

    fake.reset()
    cfg.dry_run = True
    post_update(port, text_update(name + "\n" + link, chat_id=owner, message_id=250))
    markup = fake.snapshot()[0]["params"]["reply_markup"]["inline_keyboard"][0]
    draft_id3 = markup[0]["callback_data"].split(":", 1)[1]
    fake.reset()
    post_update(port, callback_update("pub:" + draft_id3, owner, owner, 250))
    calls = fake.snapshot()
    check(
        "dry run never touches the channel",
        not any(c["params"].get("chat_id") == "@Adipo_Store" for c in calls),
        str([c["method"] for c in calls]),
    )
    dry_sent = [c for c in calls if c["method"] == "sendMessage"]
    check("dry run still sends the post somewhere", bool(dry_sent), str([c["method"] for c in calls]))
    cfg.dry_run = False

    fake.reset()
    post_update(port, text_update(name + "\n" + link, chat_id=owner, message_id=270))
    markup = fake.snapshot()[0]["params"]["reply_markup"]["inline_keyboard"][0]
    draft_id4 = markup[0]["callback_data"].split(":", 1)[1]
    stale = callback_update("pub:" + draft_id4, owner, owner, 270)
    stale["callback_query"]["id"] = "cb-stale"
    fake.reset()
    post_update(port, stale)
    calls = fake.snapshot()
    check(
        "a rejected ack does not block publishing",
        any(c["params"].get("chat_id") == "@Adipo_Store" for c in calls),
        str([c["method"] for c in calls]),
    )

    fake.reset()
    post_update(port, text_update(link, chat_id=777, message_id=260))
    calls = fake.snapshot()
    params = calls[0]["params"] if calls else {}
    check(
        "non-owner gets the plain link",
        tagged in params.get("text", "") and "reply_markup" not in params,
        str(params),
    )

    cfg.owner_chat_id = 0
    cfg.channel = ""


def test_no_token():
    print("\n[4] runs with no token at all")
    app.set_config(app.Config(bot_token="", tag="", marketplace="amazon.eg"))
    status = app.status_payload(app.get_config())
    check("status works without a token", status["status"] == "ok", str(status))
    check("status says the tag is missing", status["tag_configured"] is False, str(status))
    try:
        app.api_call("sendMessage", {"chat_id": 1, "text": "x"})
        check("sending without a token raises", False)
    except app.TelegramError as err:
        check("sending without a token raises a clear error", "BOT_TOKEN" in str(err), str(err))


def main() -> int:
    print("Amazon affiliate bot self test")
    test_link_rules()
    test_end_to_end()
    test_no_token()
    print("\n{} passed, {} failed".format(len(PASSED), len(FAILED)))
    for name, detail in FAILED:
        print("  FAILED: {} {}".format(name, detail))
    return 0 if not FAILED else 1


if __name__ == "__main__":
    raise SystemExit(main())
