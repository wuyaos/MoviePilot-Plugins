"""PTNewsWatch 紧凑来源状态与资讯列表数据页。"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

from ..core.parsers.fengchao_board import extract_fengchao_board_slug
from ..core.parsers.nexus_topic import extract_v2_forum_target
from ..core.source_instances import build_source_instances
from ..core.source_registry import SOURCE_BY_ID, SOURCES
from ..core.url_utils import safe_content_link
from .form import source_color

_URL_LINE = re.compile(r"^(?P<prefix>.*?)(?P<url>https?://\S+)$", re.I)
MAX_CONTENT_LINES = 12


def build_page(state: dict, timezone_name: str, *, config) -> list[dict]:
    state = state or {}
    last_run = state.get("last_run") or {}
    sources_state = state.get("sources") or {}
    enabled_instances = build_source_instances(config, include_disabled=False)
    normal = sum(1 for item in enabled_instances if _status(sources_state.get(item.source_id))[0] == "正常")
    failed = sum(1 for item in enabled_instances if _status(sources_state.get(item.source_id))[0] == "异常")
    recent = sorted(state.get("recent_entries") or [], key=lambda item: item.get("published_at", ""), reverse=True)
    return [
        _overview(last_run, len(enabled_instances), normal, failed, timezone_name),
        _source_health(config, enabled_instances, sources_state, timezone_name),
        _timeline(recent, timezone_name),
    ]


def _overview(last_run: dict, enabled: int, normal: int, failed: int, tz: str) -> dict:
    new_count = int(last_run.get("new_count") or 0)
    if last_run.get("notification_sent"):
        notify_text, notify_color = "已发送", "text-success"
    elif last_run:
        notify_text, notify_color = "未发送", "text-medium-emphasis"
    else:
        notify_text, notify_color = "—", "text-medium-emphasis"

    cells = [
        ("最近检查", _time(last_run.get("time"), tz), ""),
        ("启用来源", str(enabled), ""),
        ("正常", str(normal), "text-success" if normal > 0 else "text-medium-emphasis"),
        ("异常", str(failed), "text-error" if failed > 0 else "text-medium-emphasis"),
        ("本轮新增", str(new_count), "text-primary" if new_count > 0 else "text-medium-emphasis"),
        ("通知", notify_text, notify_color),
    ]
    return {"component": "VCard", "props": {"variant": "outlined", "class": "mb-3"}, "content": [
        {"component": "VCardTitle", "props": {"class": "text-subtitle-1 py-2"}, "text": "运行概览"},
        {"component": "VDivider"},
        {"component": "VCardText", "props": {"class": "pa-2"}, "content": [
            {"component": "VRow", "props": {"class": "ma-0"}, "content": [
                {"component": "VCol", "props": {"cols": 6, "sm": 4, "md": 2, "class": "pa-1"}, "content": [
                    {"component": "div", "props": {
                        "class": "rounded border pa-2 text-center h-100",
                        "style": "background: rgb(var(--v-theme-surface));",
                    }, "content": [
                        {"component": "div", "props": {
                            "class": f"text-subtitle-2 font-weight-bold {value_color}".strip(),
                        }, "text": value},
                        {"component": "div", "props": {"class": "text-caption text-medium-emphasis"}, "text": label},
                    ]},
                ]} for label, value, value_color in cells
            ]},
        ]},
    ]}


def _source_health(config, enabled_instances: list, source_state: dict, tz: str) -> dict:
    tiles: list[dict] = []
    disabled_sources = [source for source in SOURCES if not config.source_enabled(source.source_id)]
    for source in SOURCES:
        if not config.source_enabled(source.source_id):
            continue
        source_instances = [item for item in enabled_instances if item.base_id == source.source_id]
        for index, instance in enumerate(source_instances, 1):
            status = source_state.get(instance.source_id) or {}
            label, color = _status(status)
            detail = _instance_label(instance.url, index)
            tile_body: list[dict] = [
                {"component": "div", "props": {"class": "d-flex align-center ga-2"}, "content": [
                    {"component": "VIcon", "props": {"icon": "mdi-circle", "size": 9, "color": color}},
                    {"component": "span", "props": {"class": "text-body-2 font-weight-medium text-truncate"}, "text": instance.title},
                    {"component": "VSpacer"},
                    {"component": "VChip", "props": {"size": "x-small", "color": color, "variant": "tonal"}, "text": label},
                ]},
                {"component": "div", "props": {"class": "mt-1"}, "content": [
                    _source_link(detail, instance.url, source_color(instance.base_id)),
                ]},
                {"component": "div", "props": {"class": "text-caption text-medium-emphasis mt-1"}, "text": (
                    f"最近成功 {_time(status.get('last_success_at'), tz)} · "
                    f"新增 {status.get('last_new_count', 0)} · 已见 {len(status.get('seen_entry_ids') or [])}"
                )},
            ]
            if status.get("last_error"):
                tile_body.append({
                    "component": "div",
                    "props": {"class": "text-caption text-error mt-1"},
                    "text": str(status.get("last_error")),
                })
            tiles.append({"component": "VCol", "props": {"cols": 12, "sm": 6, "md": 4, "class": "pa-1"}, "content": [
                {"component": "div", "props": {
                    "class": "rounded border pa-2 h-100",
                    "style": "background: rgb(var(--v-theme-surface));",
                }, "content": tile_body},
            ]})

    body_content: list[dict] = []
    if tiles:
        body_content.append({"component": "VRow", "props": {"class": "ma-0"}, "content": tiles})
    else:
        body_content.append({
            "component": "div",
            "props": {"class": "text-body-2 text-medium-emphasis px-1 py-2"},
            "text": "暂无已启用来源，请前往配置页开启",
        })

    if disabled_sources:
        body_content.append({
            "component": "div",
            "props": {"class": "d-flex align-center flex-wrap ga-1 mt-2 pt-2 border-t"},
            "content": [
                {"component": "span", "props": {"class": "text-caption text-medium-emphasis mr-1"}, "text": "未启用"},
                *[
                    {"component": "VChip", "props": {"size": "x-small", "variant": "tonal", "color": "grey"}, "text": source.title}
                    for source in disabled_sources
                ],
            ],
        })

    return {"component": "VCard", "props": {"variant": "outlined", "class": "mb-3"}, "content": [
        {"component": "VCardTitle", "props": {"class": "text-subtitle-1 py-2"}, "text": "来源状态"},
        {"component": "VDivider"},
        {"component": "VCardText", "props": {"class": "pa-2"}, "content": body_content},
    ]}


def _timeline(entries: list[dict], tz: str) -> dict:
    items: list[dict] = []
    for entry in entries:
        base_id = entry.get("base_source_id") or str(entry.get("source_id") or "").split("#", 1)[0]
        source = SOURCE_BY_ID.get(base_id)
        source_title = entry.get("source_title") or (source.title if source else base_id)
        author = str(entry.get("author") or "").strip()
        meta_content: list[dict] = [
            {"component": "VChip", "props": {
                "size": "x-small", "variant": "tonal", "color": source_color(base_id),
            }, "text": source_title},
        ]
        if author:
            meta_content.append({"component": "span", "props": {"class": "text-caption text-medium-emphasis"}, "text": author})
        meta_content.extend([
            {"component": "VSpacer"},
            {"component": "span", "props": {"class": "text-caption text-medium-emphasis"}, "text": _time(entry.get("published_at"), tz)},
        ])
        title_node = _link_or_text(entry.get("title") or "无标题", entry.get("link") or "")
        items.append({"component": "VListItem", "props": {"class": "px-0 py-1"}, "content": [
            {"component": "div", "props": {"class": "w-100 border-b pa-3"}, "content": [
                {"component": "div", "props": {"class": "d-flex align-center flex-wrap ga-2 mb-1"}, "content": meta_content},
                {"component": "div", "props": {"class": "mb-1"}, "content": [title_node]},
                *_content_nodes(entry.get("content") or ""),
            ]},
        ]})

    header_badges: list[dict] = [
        {"component": "VChip", "props": {"size": "x-small", "variant": "tonal", "color": "primary"}, "text": f"{len(entries)} 条"},
    ]
    for base_id, title, count in _source_distribution(entries):
        header_badges.append({
            "component": "VChip",
            "props": {"size": "x-small", "variant": "tonal", "color": source_color(base_id)},
            "text": f"{title} {count}",
        })

    content = [{"component": "VAlert", "props": {"type": "info", "variant": "tonal", "density": "compact", "text": "暂无资讯。"}}] if not items else [
        {"component": "VList", "props": {"density": "compact", "class": "pa-0"}, "content": items}
    ]
    return {"component": "VCard", "props": {"variant": "outlined", "class": "mb-3"}, "content": [
        {"component": "VCardTitle", "props": {"class": "text-subtitle-1 py-2 d-flex align-center flex-wrap ga-2"}, "content": [
            {"component": "span", "text": "资讯时间轴"},
            {"component": "VSpacer"},
            {"component": "div", "props": {"class": "d-flex align-center flex-wrap ga-1"}, "content": header_badges},
        ]},
        {"component": "VDivider"},
        {"component": "VCardText", "props": {
            "class": "pa-2", "style": "max-height: 640px; overflow-y: auto; overscroll-behavior: contain;",
        }, "content": content},
    ]}


def _source_distribution(entries: list[dict]) -> list[tuple[str, str, int]]:
    counts: dict[str, int] = {}
    titles: dict[str, str] = {}
    for entry in entries:
        base_id = entry.get("base_source_id") or str(entry.get("source_id") or "").split("#", 1)[0]
        if not base_id:
            continue
        source = SOURCE_BY_ID.get(base_id)
        counts[base_id] = counts.get(base_id, 0) + 1
        if base_id not in titles:
            titles[base_id] = entry.get("source_title") or (source.title if source else base_id)
    ranked = sorted(counts.items(), key=lambda item: -item[1])[:4]
    return [(base_id, titles[base_id], count) for base_id, count in ranked]


def _content_nodes(content: str) -> list[dict]:
    all_lines = str(content or "").splitlines()
    truncated = len(all_lines) > MAX_CONTENT_LINES
    nodes: list[dict] = []
    for line in all_lines[:MAX_CONTENT_LINES]:
        stripped = line.strip()
        if stripped.startswith("> "):
            nodes.append({"component": "div", "props": {
                "class": "text-body-2 text-medium-emphasis pl-3 py-1 border-s",
                "style": "line-height: 1.65;",
            }, "text": stripped[2:].strip()})
            continue
        if stripped.startswith("- "):
            nodes.append({"component": "div", "props": {
                "class": "text-body-2 pl-2", "style": "line-height: 1.65;",
            }, "text": f"• {stripped[2:].strip()}"})
            continue
        match = _URL_LINE.match(stripped)
        if match and safe_content_link(match.group("url")):
            row = []
            if match.group("prefix").strip():
                row.append({"component": "span", "props": {"class": "text-body-2"}, "text": match.group("prefix").strip()})
            row.append(_link_or_text(match.group("url"), match.group("url"), compact=True))
            nodes.append({"component": "div", "props": {"class": "d-flex align-center flex-wrap ga-1"}, "content": row})
        else:
            nodes.append({"component": "div", "props": {
                "class": "text-body-2", "style": "white-space: pre-wrap; line-height: 1.65; min-height: 0.5rem;",
            }, "text": line})
    if truncated:
        nodes.append({"component": "div", "props": {
            "class": "text-caption text-medium-emphasis mt-1",
        }, "text": "…全文请点击标题查看原帖"})
    return nodes


def _source_link(label: str, url: str, color: str) -> dict:
    link = safe_content_link(url)
    if not link:
        return {"component": "span", "props": {"class": "text-caption text-medium-emphasis"}, "text": label}
    return {"component": "VBtn", "props": {
        "href": link, "target": "_blank", "rel": "noopener noreferrer",
        "variant": "text", "size": "x-small", "density": "compact",
        "color": color, "class": "text-caption text-none px-0",
        "style": "height: auto; min-width: 0;",
    }, "text": label}


def _link_or_text(title: str, url: str, compact: bool = False) -> dict:
    link = safe_content_link(url)
    title_class = "text-body-2" if compact else "text-subtitle-1 font-weight-medium"
    if not link:
        return {"component": "span", "props": {
            "class": title_class,
            "style": "white-space: normal; word-break: break-word; text-align: left;",
        }, "text": title}
    return {"component": "VBtn", "props": {
        "href": link, "target": "_blank", "rel": "noopener noreferrer",
        "variant": "text", "size": "small" if compact else "default",
        "class": f"{title_class} text-none {'px-1' if compact else 'px-0'}",
        "density": "compact",
        "style": "height: auto; white-space: normal; word-break: break-word; text-align: left;",
    }, "text": title}


def _status(status: dict | None) -> tuple[str, str]:
    if status and status.get("last_error"):
        return "异常", "error"
    if status and status.get("last_success_at"):
        return "正常", "success"
    return "待检查", "warning"


def _instance_label(url: str, index: int) -> str:
    parsed = urlsplit(url)
    query = parse_qs(parsed.query)
    topic = (query.get("topicid") or [""])[0]
    if topic:
        return f"topicid={topic}"
    v2 = extract_v2_forum_target(url)
    if v2:
        kind, value = v2
        return f"topicid={value}" if kind == "topic" else f"pid={value}"
    board_slug = extract_fengchao_board_slug(url)
    if board_slug:
        return f"board={board_slug}"
    return f"地址 {index}"


def _time(value, timezone_name: str) -> str:
    if not value:
        return "—"
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(ZoneInfo(timezone_name)).strftime("%m-%d %H:%M")
    except Exception:
        return str(value)[:16]
