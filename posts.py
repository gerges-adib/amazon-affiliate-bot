# -*- coding: utf-8 -*-
"""Channel post building and the guard rails around it.

The rules live here, in code, so a post cannot break them by accident:

- the disclosure sentence is always appended, whatever the name says;
- prices, currency, percentages, discount wording and urgency wording are
  refused before a post is ever built;
- nothing is fetched from Amazon: the product name is only what the owner typed.
"""

from __future__ import annotations

import re
from typing import List, Tuple

DEFAULT_DISCLOSURE = (
    "اللينكات أفلييت: باخد عمولة صغيرة من أمازون من غير أي زيادة في السعر."
)

# (label shown to the owner, pattern)
FORBIDDEN = [
    ("سعر أو عملة", r"(جنيه|ج\.?\s?م\b|EGP|ريال|درهم|دينار|\$|USD|SAR|AED|EUR|€|£)"),
    ("نسبة مئوية", r"[%٪]"),
    (
        "كلام خصم",
        r"(خصم|تخفيض|بدل\s*ما|بدلاً?\s*من|أرخص|وفر|وفّر|عرض\s*خاص|عروض|صفقة|discount|offer|deal|sale)",
    ),
    (
        "كلام إلحاح",
        r"(لفترة\s*محدودة|آخر\s*قطعة|الكمية\s*محدودة|اطلب\s*الآن|اشتري\s*الآن|بسرعة|النهاردة\s*بس|اليوم\s*فقط|حتى\s*نفاد|limited\s*time|while\s*stocks)",
    ),
    ("سعر مكتوب", r"\d+\s*(جنيه|ج\.?\s?م\b|EGP|ريال|درهم)"),
    ("سعر مكتوب", r"(السعر|سعر)\s*[:：]?\s*\d"),
]

_COMPILED = [(label, re.compile(pattern, re.I)) for label, pattern in FORBIDDEN]


def check_text(name: str) -> Tuple[bool, str, str]:
    """Return (ok, label, matched_text) for a product name the owner typed."""
    for label, pattern in _COMPILED:
        match = pattern.search(name or "")
        if match:
            return False, label, match.group(0)
    return True, "", ""


def build_post(name: str, url: str, disclosure: str = DEFAULT_DISCLOSURE) -> str:
    """The exact text that will be published. Disclosure is never optional."""
    clean_name = (name or "").strip()
    post = "{}\n\n{}\n\n{}".format(clean_name, url.strip(), disclosure.strip())
    if disclosure.strip() not in post:  # belt and braces
        raise ValueError("disclosure missing from post")
    return post


def split_name_and_links(text: str, urls: List[str]) -> str:
    """What the owner typed minus the links, keeping his own wording and lines."""
    leftover = text or ""
    for url in urls:
        leftover = leftover.replace(url, " ")
    leftover = re.sub(r"[ \t]+", " ", leftover)
    leftover = re.sub(r"\n\s*\n+", "\n", leftover)
    return leftover.strip(" \n\t-–—•,،")


def post_message_id_from_url(text: str) -> int:
    match = re.search(r"t\.me/[\w_]+/(\d+)", text or "")
    return int(match.group(1)) if match else 0
