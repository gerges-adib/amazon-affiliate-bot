"""Amazon link rewriting for the affiliate bot.

The bot never scrapes Amazon. It takes a link the user already has, pulls the
ASIN out of the URL, and rebuilds a clean product link carrying the owner's
Associates tag. Short links (amzn.eu, a.co, amzn.to) are resolved by reading
only the HTTP redirect headers, never page content.
"""

from __future__ import annotations

import re
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Callable, List, Optional
from urllib.parse import urljoin, urlsplit

# Every Amazon storefront we can recognise. A host must match one of these
# exactly (or as a subdomain) to count as Amazon.
MARKETPLACES = (
    "amazon.eg",
    "amazon.com",
    "amazon.co.uk",
    "amazon.de",
    "amazon.fr",
    "amazon.it",
    "amazon.es",
    "amazon.nl",
    "amazon.se",
    "amazon.pl",
    "amazon.com.tr",
    "amazon.ae",
    "amazon.sa",
    "amazon.in",
    "amazon.co.jp",
    "amazon.ca",
    "amazon.com.au",
    "amazon.com.br",
    "amazon.com.mx",
    "amazon.sg",
    "amazon.com.be",
    "amazon.ie",
    "amazon.cn",
)

# Link shorteners Amazon hands out from its share buttons.
SHORT_HOSTS = (
    "amzn.eu",
    "amzn.to",
    "amzn.asia",
    "amzn.in",
    "amzn.com",
    "a.co",
)

ASIN_PATH_RE = re.compile(
    r"/(?:dp|gp/product|gp/aw/d|gp/aw/dp|product|o/asin|exec/obidos/asin|asin)"
    r"/([A-Za-z0-9]{10})(?=[/?#]|$)",
    re.I,
)
BARE_SEGMENT_RE = re.compile(r"^[A-Za-z0-9]{10}$")
TAG_RE = re.compile(r"^[A-Za-z0-9._-]{1,32}$")

# Any http(s) link in the message, plus bare "www."/"amazon.x/" style links.
URL_TOKEN_RE = re.compile(r"(?:https?://|www\.)[^\s<>\"'«»]+", re.I)
BARE_AMAZON_RE = re.compile(
    r"(?<![\w./@-])(?:[a-z0-9-]+\.)*(?:amazon\.[a-z]{2,4}(?:\.[a-z]{2})?|amzn\.(?:eu|to|asia|in|com)|a\.co)"
    r"/[^\s<>\"'«»]*",
    re.I,
)
TRAILING_JUNK = ".,;:!?)]}»\"'"

REASON_NOT_AMAZON = "not_amazon"
REASON_NO_ASIN = "no_asin"
REASON_SHORT_UNRESOLVED = "short_unresolved"
REASON_BAD_URL = "bad_url"


class ShortLinkError(Exception):
    """A short link could not be resolved to an Amazon product URL."""


@dataclass
class LinkResult:
    ok: bool
    input_url: str
    url: str = ""
    asin: str = ""
    reason: str = ""
    host: str = ""
    source_marketplace: str = ""
    final_marketplace: str = ""
    converted: bool = False


def normalize_url(raw: str) -> str:
    raw = raw.strip().strip("<>\"'")
    if not raw:
        return raw
    if "://" not in raw:
        return "https://" + raw
    return raw


def host_of(url: str) -> str:
    try:
        host = urlsplit(normalize_url(url)).hostname or ""
    except ValueError:
        return ""
    return host.rstrip(".").lower()


def _matches(host: str, domains) -> bool:
    return any(host == d or host.endswith("." + d) for d in domains)


def is_marketplace_host(host: str) -> bool:
    return _matches(host, MARKETPLACES)


def is_short_host(host: str) -> bool:
    return _matches(host, SHORT_HOSTS)


def marketplace_of(host: str) -> str:
    for d in MARKETPLACES:
        if host == d or host.endswith("." + d):
            return d
    return ""


def valid_tag(tag: str) -> bool:
    return bool(TAG_RE.match(tag or ""))


def extract_urls(text: str) -> List[str]:
    """Pull candidate links out of a message, in order, without duplicates."""
    found: List[str] = []
    seen = set()
    for match in URL_TOKEN_RE.finditer(text or ""):
        url = match.group(0).rstrip(TRAILING_JUNK)
        if url and url not in seen:
            seen.add(url)
            found.append(url)
    for match in BARE_AMAZON_RE.finditer(text or ""):
        url = match.group(0).rstrip(TRAILING_JUNK)
        if not url or url in seen:
            continue
        if any(url in f or f in url for f in found):
            continue
        seen.add(url)
        found.append(url)
    return found


def extract_asin(url: str) -> str:
    parts = urlsplit(normalize_url(url))
    path = parts.path or ""
    match = ASIN_PATH_RE.search(path)
    if match:
        return match.group(1).upper()
    for segment in path.split("/"):
        if BARE_SEGMENT_RE.match(segment) and (segment.isdigit() or segment.upper().startswith("B0")):
            return segment.upper()
    return ""


def build_link(asin: str, marketplace: str, tag: str) -> str:
    return "https://www.{}/dp/{}?tag={}".format(marketplace, asin, tag)


def http_head(url: str, timeout: float = 8.0) -> Optional[str]:
    """Return the Location header for one hop, or None when the hop is not a redirect.

    HEAD only: we read headers, never a page body. Tests replace this function.
    """

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
            return None

    opener = urllib.request.build_opener(NoRedirect)
    req = urllib.request.Request(
        url,
        method="HEAD",
        headers={
            "User-Agent": "Mozilla/5.0 (compatible; AffiliateLinkBot/1.0)",
            "Accept": "*/*",
        },
    )
    try:
        with opener.open(req, timeout=timeout) as resp:
            return resp.headers.get("Location")
    except urllib.error.HTTPError as err:
        if 300 <= err.code < 400:
            return err.headers.get("Location")
        if err.code in (403, 405, 501):
            # Some shorteners refuse HEAD. Ask with GET but never read the body.
            return _get_location(opener, url, timeout) or None
        raise ShortLinkError("short link returned HTTP {}".format(err.code)) from err


def _get_location(opener, url: str, timeout: float) -> Optional[str]:
    req = urllib.request.Request(
        url,
        method="GET",
        headers={
            "User-Agent": "Mozilla/5.0 (compatible; AffiliateLinkBot/1.0)",
            "Accept": "*/*",
        },
    )
    try:
        with opener.open(req, timeout=timeout) as resp:
            return resp.headers.get("Location")
    except urllib.error.HTTPError as err:
        if 300 <= err.code < 400:
            return err.headers.get("Location")
        raise ShortLinkError("short link returned HTTP {}".format(err.code)) from err


def resolve_short_url(url: str, max_hops: int = 6) -> str:
    """Follow redirects until we land on an Amazon host. No page content is read."""
    current = normalize_url(url)
    for _ in range(max_hops):
        host = host_of(current)
        if is_marketplace_host(host):
            return current
        location = http_head(current)
        if not location:
            raise ShortLinkError("no redirect from {}".format(host or current))
        current = normalize_url(urljoin(current, location))
        if is_marketplace_host(host_of(current)):
            return current
    raise ShortLinkError("too many redirects")


def rewrite(
    raw_url: str,
    tag: str,
    marketplace: str = "amazon.eg",
    keep_source_marketplace: bool = False,
    resolver: Optional[Callable[[str], str]] = None,
) -> LinkResult:
    """Turn one link into a tagged product link, or explain why it cannot be."""
    url = normalize_url(raw_url)
    host = host_of(url)
    if not host:
        return LinkResult(ok=False, input_url=raw_url, reason=REASON_BAD_URL)

    via_short = is_short_host(host)
    if via_short:
        resolve = resolver or resolve_short_url
        try:
            url = resolve(url)
        except ShortLinkError:
            return LinkResult(
                ok=False, input_url=raw_url, reason=REASON_SHORT_UNRESOLVED, host=host
            )
        host = host_of(url)

    if not is_marketplace_host(host):
        return LinkResult(ok=False, input_url=raw_url, reason=REASON_NOT_AMAZON, host=host)

    asin = extract_asin(url)
    if not asin:
        # A short link that lands on a storefront page instead of a product is
        # most likely expired or truncated; asking for the full link helps more
        # than explaining ASINs.
        return LinkResult(
            ok=False,
            input_url=raw_url,
            reason=REASON_SHORT_UNRESOLVED if via_short else REASON_NO_ASIN,
            host=host,
            source_marketplace=marketplace_of(host),
        )

    source = marketplace_of(host)
    target = source if (keep_source_marketplace and source) else marketplace
    return LinkResult(
        ok=True,
        input_url=raw_url,
        url=build_link(asin, target, tag),
        asin=asin,
        host=host,
        source_marketplace=source,
        final_marketplace=target,
        converted=bool(source) and source != target,
    )


def rewrite_all(
    text: str,
    tag: str,
    marketplace: str = "amazon.eg",
    keep_source_marketplace: bool = False,
    resolver: Optional[Callable[[str], str]] = None,
    limit: int = 5,
) -> List[LinkResult]:
    urls = extract_urls(text)[:limit]
    return [
        rewrite(u, tag, marketplace, keep_source_marketplace, resolver=resolver) for u in urls
    ]
