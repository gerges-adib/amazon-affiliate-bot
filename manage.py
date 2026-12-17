#!/usr/bin/env python3
"""Small helper for wiring the bot to Telegram.

    python manage.py info
    python manage.py set-webhook --url https://your-service.onrender.com
    python manage.py delete-webhook

Reads BOT_TOKEN and TELEGRAM_WEBHOOK_SECRET from the environment.
"""

from __future__ import annotations

import argparse
import json
import os
import sys

import app


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("info", help="show the bot identity and webhook state")
    set_hook = sub.add_parser("set-webhook", help="point Telegram at this service")
    set_hook.add_argument("--url", required=True, help="public base URL of the service")
    sub.add_parser("delete-webhook", help="stop deliveries")

    args = parser.parse_args(argv)
    cfg = app.get_config()
    if not cfg.bot_token:
        print("BOT_TOKEN is not set", file=sys.stderr)
        return 2

    try:
        if args.command == "info":
            me = app.api_call("getMe", {})
            hook = app.api_call("getWebhookInfo", {})
            print(json.dumps({"me": me, "webhook": hook}, indent=2, ensure_ascii=False))
            return 0

        if args.command == "set-webhook":
            base = args.url.rstrip("/")
            params = {
                "url": base + "/telegram",
                "allowed_updates": ["message", "edited_message", "callback_query"],
                "drop_pending_updates": True,
            }
            if cfg.webhook_secret:
                params["secret_token"] = cfg.webhook_secret
            print(json.dumps(app.api_call("setWebhook", params), indent=2, ensure_ascii=False))
            return 0

        if args.command == "delete-webhook":
            print(json.dumps(app.api_call("deleteWebhook", {}), indent=2, ensure_ascii=False))
            return 0
    except app.TelegramError as err:
        print("Telegram error: {}".format(err), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
