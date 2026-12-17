# Amazon affiliate link bot

A small Telegram bot: send it an Amazon product link, get the same product back
as a clean link carrying your Associates tag, ready to post. Send a product
photo with the link and it returns the photo and the tagged link together.

No third-party packages. Python 3.10+ standard library only.

## What it does

- Takes any Amazon link shape: `amazon.eg/dp/...`, `/gp/product/...`,
  `/gp/aw/d/...`, `/Some-Title/dp/...`, `/‑/en/dp/...`, links with tracking junk
  (`?ref=`, `?keywords=`, `?qid=`, `?th=1`), links without `https://`, and short
  links (`amzn.eu`, `amzn.to`, `a.co`, `amzn.asia`, `amzn.in`).
- Pulls the ASIN out and rebuilds one canonical link:
  `https://www.<marketplace>/dp/<ASIN>?tag=<your tag>`
- Drops every tracking parameter and any foreign tag that came with the link.
- Rejects anything that is not Amazon, and says why (not Amazon / not a product
  page / short link that would not resolve).
- Photo plus link in one message: replies with the same photo and the tagged
  link as its caption. Photo first and link second also works (the photo is
  remembered for 15 minutes).
- The tag and marketplace come from environment variables, never from code, so
  one copy of the bot serves any Associates account.

## Publishing channel posts

The owner sends the bot a message with an Amazon link and the product name on
another line. The bot answers with the exact post it would publish, with the
product name as typed, the tagged link, and the disclosure line at the end, and
two buttons underneath:

- **انشر** publishes it to the channel and replies with the post number and link.
- **عدّل** asks for a corrected name and shows a fresh preview.

If the link arrives without a name, the bot asks for the name in one line. It
never fetches the product page and never invents a title.

The rules are in the code, in `posts.py`, not in the wording of a prompt:

- the disclosure sentence is appended to every post, whatever the name says;
- a name containing a price, a currency, a percentage, discount wording
  ("خصم", "بدل ما", "أرخص", "عرض خاص") or urgency wording ("آخر قطعة",
  "لفترة محدودة", "اشتري الآن") is refused with the exact offending words quoted
  back, and no preview is built;
- publishing is refused for any chat or user other than `PUBLISH_OWNER_CHAT_ID`,
  checked on the button press itself;
- a used preview cannot publish twice, and previews expire after two hours.

Set `DRY_RUN=1` to make **انشر** send the post to the owner's own chat instead
of the channel. That is how the publish path is tested without putting anything
on the live channel.

## What it deliberately does not do

- It never fetches an Amazon product page. For a short link it reads only the
  HTTP redirect headers to find the product URL, and stops as soon as it lands
  on an Amazon host.
- It does not shorten, wrap or hide the link. The tagged link goes out exactly
  as built, because Amazon's operating agreement forbids cloaking affiliate
  links and hiding the tag.
- It does not generate clicks, open links, or scrape prices, titles or images.

## Quick start

```bash
cd amazon-affiliate-bot
export AFFILIATE_TAG=your-tag-21
export BOT_TOKEN=123456:your-botfather-token
export MARKETPLACE=amazon.eg
python app.py --poll          # talk to it in Telegram right away
```

For a server, run `python app.py` and point Telegram at it:

```bash
export BOT_TOKEN=...
export TELEGRAM_WEBHOOK_SECRET=$(python3 -c "import secrets;print(secrets.token_urlsafe(32))")
python manage.py set-webhook --url https://your-service.onrender.com
python manage.py info
```

## Environment variables

| Variable | Default | Meaning |
| --- | --- | --- |
| `BOT_TOKEN` | none | BotFather token. Required to talk to Telegram. |
| `AFFILIATE_TAG` | none | Your Associates tag, e.g. `gerges-21`. Required to build links. |
| `MARKETPLACE` | `amazon.eg` | Storefront used in the outgoing link. |
| `KEEP_SOURCE_MARKETPLACE` | off | `1` keeps the link's own storefront instead of converting it to `MARKETPLACE`. |
| `PUBLIC_URL` | Render's `RENDER_EXTERNAL_URL` | Base URL of this service. When set, the bot registers its own webhook at startup. |
| `TELEGRAM_WEBHOOK_SECRET` | none | If set, requests without this secret header are refused with 401. |
| `ALLOWED_CHAT_IDS` | empty | Comma-separated chat ids allowed to use the bot. Empty means anyone who finds it. |
| `MAX_LINKS` | `5` | Links handled per message. |
| `CHANNEL_ID` | empty | Channel the bot publishes to, e.g. `@Adipo_Store`. Empty turns the post flow off. |
| `PUBLISH_OWNER_CHAT_ID` | `0` | The only chat allowed to preview and publish. Empty means nobody can. |
| `DISCLOSURE` | built-in Arabic line | The affiliate disclosure appended to every post. |
| `DRY_RUN` | off | `1` sends published posts to the owner's chat instead of the channel. |
| `PORT` | `8080` | Webhook port. |
| `LOG_LEVEL` | `INFO` | Log verbosity. |

Links are always built for `MARKETPLACE`. A link from another storefront (for
example `amazon.com`) is converted to it and the reply says so, because an
`amazon.eg` tag earns nothing on `amazon.com`.

## Deploying on Render

1. Push this folder to a Git repo (or upload it as a zip and let Render build it).
2. New → Web Service → Python.
   - Build: `pip install -r requirements.txt`
   - Start: `python app.py`
3. Add the environment variables above. `render.yaml` in this folder does the
   same thing if you use a Blueprint.
4. The webhook registers itself: Render sets `RENDER_EXTERNAL_URL`, so on boot
   the bot calls `setWebhook` for `<service URL>/telegram` and logs the result.
   `GET /` shows `webhook_registered` and the bot's username. If you deploy
   somewhere that does not set that variable, set `PUBLIC_URL` yourself, or run
   `python manage.py set-webhook --url https://your-host` once.
5. Open the bot in Telegram and press Start. The free Render plan sleeps when
   idle; the first message after a sleep can take ~30 seconds while it wakes.

Health check: `GET /` returns
`{"status":"ok","tag_configured":true,"marketplace":"amazon.eg","webhook_registered":true,"bot_username":"...",...}`.
It never returns the token or the secret.

## Testing without a token

```bash
python selftest.py
```

107 assertions. The suite runs the link rules and then drives the real webhook
server against a fake Telegram API, asserting exactly what would be sent:
welcome, tagged link, photo plus caption, cached photo, rejections, wrong
secret, Telegram errors, missing tag, the long-caption split, and the whole post
flow — preview text identical to the published text, both buttons, a stranger's
button press refused, a used preview refusing to publish twice, price and
urgency names refused, edit-then-republish, and dry run never touching the
channel. It needs no token and no Amazon access.

## Amazon Associates checklist

Read this before posting links anywhere.

- **Add your Telegram channel as a traffic source.** Associates → Account
  Settings → Edit your traffic sources. Undeclared channels can get the account
  closed and the commission cancelled.
- **Disclose that the links are affiliate links.** A line in the channel
  description or on each post ("فيه لينكات أفلييت، لو اشتريت منّها باخد عمولة")
  is required by the operating agreement and by most platform rules.
- **One tag per person.** The tag belongs to the account holder. If you sell or
  give this bot to someone else, they run it with their own `AFFILIATE_TAG`.
  Sharing a tag means their sales pay you, which the operating agreement treats
  as a violation for both accounts.
- **Do not cloak or redirect the link.** Post the `https://www.amazon.xx/dp/...?tag=...`
  link the bot gives you. Wrapping it in another shortener or a redirect page
  breaks the rules and can void the commission.
- **Do not put affiliate links in email, PDFs, ebooks or offline material.**
  Amazon forbids it outside approved channels.
- **Product photos:** a photo from the Amazon product page is fine to reuse in
  an affiliate post. A photo a seller shot themselves belongs to them.

## Files

```
app.py          webhook server, Telegram calls, message handling
affiliate.py    link parsing, ASIN extraction, canonical link building
messages.py     every user-facing string (Arabic), easy to edit or translate
manage.py       set-webhook / delete-webhook / info
selftest.py     offline test suite (no token, no network)
posts.py        post text, disclosure, and the price/urgency guard rails
smoke.py        starts the real server and the real polling loop against a fake API
render.yaml     Render blueprint
Procfile        start command for Heroku-style hosts
.env.example    copy to .env for local runs
```

## Notes

- Photos are re-sent by Telegram `file_id`, so nothing is downloaded or stored.
- Replies use plain text with the preview disabled; the link stays clickable.
- A message with more than `MAX_LINKS` links handles the first `MAX_LINKS`.
- The bot keeps no database. The only state is the 15-minute photo cache in
  memory, which is lost on restart.
