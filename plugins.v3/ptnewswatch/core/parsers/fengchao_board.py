"""蜂巢新版（fengchao.chat）版块 JSON 帖子列表解析器。"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit

from ..models import ForumEntry, SourceSpec
from ..url_utils import safe_content_link
from .content import markdown_to_text

_BOARD_PATH = re.compile(r"^/boards/(?P<slug>[A-Za-z0-9_-]+)(?:/|$)")


def extract_fengchao_board_slug(url: str) -> str:
    """从 https://fengchao.chat/boards/<slug> 提取版块 slug。"""
    path = urlsplit(str(url or "")).path or ""
    match = _BOARD_PATH.match(path)
    return match.group("slug") if match else ""


def parse_fengchao_board_posts(
    payload: Any,
    source: SourceSpec,
    origin_base: str,
    *,
    target_slug: str,
) -> list[ForumEntry]:
    """解析 /api/boards/<slug>/posts?sort=new 返回的帖子列表，过滤跨版全局置顶。"""
    if not isinstance(payload, dict):
        raise ValueError("蜂巢接口响应结构无效")
    code = payload.get("code")
    if code not in (None, 0):
        message = str(payload.get("message") or f"接口错误 code={code}").strip()
        raise ValueError(f"蜂巢接口异常：{message}")
    data = payload.get("data")
    items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(items, list):
        raise ValueError("蜂巢接口缺少帖子列表")

    base = str(origin_base or "").rstrip("/")
    expected_slug = (target_slug or "").strip().lower()
    entries: list[ForumEntry] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        pin_scope = str(item.get("pinScope") or "").strip().upper()
        if pin_scope == "GLOBAL":
            continue
        item_board = str(item.get("boardSlug") or "").strip().lower()
        if expected_slug and item_board and item_board != expected_slug:
            continue

        slug = str(item.get("slug") or "").strip()
        raw_id = str(item.get("id") or "").strip()
        if not slug and not raw_id:
            continue

        link = safe_content_link(f"{base}/posts/{slug}") if (base and slug) else ""
        entry_id = f"{base}/posts/{slug}" if (base and slug) else f"fengchao:{raw_id}"
        title = str(item.get("title") or "").strip() or f"蜂巢主题 #{slug or raw_id}"
        author = str(item.get("authorName") or item.get("authorUsername") or "").strip()
        published = _parse_iso_time(item.get("publishedAtRaw") or item.get("createdAt"))
        content = markdown_to_text(str(item.get("excerpt") or ""))

        entries.append(ForumEntry(
            source_id=source.source_id,
            entry_id=entry_id,
            title=title,
            author=author,
            content=content,
            link=link,
            published_at=published,
            source_title=source.title,
            base_source_id=source.base_id,
        ))
    return entries


def _parse_iso_time(value: Any) -> datetime:
    text = str(value or "").strip()
    if not text:
        return datetime.now(timezone.utc)
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except ValueError:
        return datetime.now(timezone.utc)
