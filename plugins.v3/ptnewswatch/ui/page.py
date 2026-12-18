"""PTNewsWatch 紧凑来源状态与按日分组资讯时间轴数据页。"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

from ..core.parsers.fengchao_board import extract_fengchao_board_slug
from ..core.parsers.nexus_topic import extract_v2_forum_target
from ..core.source_instances import build_source_instances
from ..core.source_registry import SOURCE_BY_ID, SOURCES
from ..core.url_utils import safe_content_link
from .form import source_color

_URL_LINE = re.compile(r"^(?P<prefix>.*?)(?P<url>https?://\S+)$", re.I)
MAX_CONTENT_LINES = 6
MAX_LINE_CHARS = 240

_SHORT_SOURCE_LABELS: dict[str, str] = {
    "pter_digest": "PTerClub",
    "tjupt_digest": "TJUPT",
    "fengchao_pt": "蜂巢",
    "invites_pt_fy": "药丸",
}

_SOURCE_ACCENT_HEX: dict[str, str] = {
    "pter_digest": "#607D8B",
    "tjupt_digest": "#5C6BC0",
    "fengchao_pt": "#F59E0B",
    "invites_pt_fy": "#AB47BC",
}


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
                    _source_link(detail, instance.url, instance.base_id),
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
    list_children: list[dict] = []
    today_date = datetime.now(ZoneInfo(tz)).date()
    grouped: list[tuple[str, list[dict]]] = []
    group_map: dict[str, list[dict]] = {}
    for entry in entries:
        day_label = _day_label(entry.get("published_at"), tz, today_date)
        if day_label not in group_map:
            group_map[day_label] = []
            grouped.append((day_label, group_map[day_label]))
        group_map[day_label].append(entry)

    for day_label, day_entries in grouped:
        list_children.append({
            "component": "div",
            "props": {"class": "d-flex align-center ga-2 px-1 pt-2 pb-1"},
            "content": [
                {"component": "span", "props": {"class": "text-caption font-weight-bold text-medium-emphasis"}, "text": day_label},
                {"component": "VChip", "props": {"size": "x-small", "variant": "tonal", "color": "grey"}, "text": f"{len(day_entries)} 条"},
                {"component": "VDivider"},
            ],
        })
        for entry in day_entries:
            list_children.append(_timeline_item(entry, tz))

    header_badges: list[dict] = [
        {"component": "VChip", "props": {"size": "x-small", "variant": "tonal", "color": "primary"}, "text": f"{len(entries)} 条"},
    ]
    for base_id, short_label, count in _source_distribution(entries):
        header_badges.append({
            "component": "VChip",
            "props": {"size": "x-small", "variant": "tonal", "color": source_color(base_id)},
            "text": f"{short_label} {count}",
        })

    content = [{"component": "VAlert", "props": {"type": "info", "variant": "tonal", "density": "compact", "text": "暂无资讯。"}}] if not list_children else [
        {"component": "VList", "props": {"density": "compact", "class": "pa-0 bg-transparent"}, "content": list_children}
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


def _timeline_item(entry: dict, tz: str) -> dict:
    base_id = entry.get("base_source_id") or str(entry.get("source_id") or "").split("#", 1)[0]
    short_label = _short_source_label(base_id, entry.get("source_title"))
    author = str(entry.get("author") or "").strip()
    link = safe_content_link(entry.get("link") or "")
    accent = _SOURCE_ACCENT_HEX.get(base_id, "#1976D2")

    meta_content: list[dict] = [
        {"component": "VChip", "props": {
            "size": "x-small", "variant": "tonal", "color": source_color(base_id),
        }, "text": short_label},
    ]
    if author:
        meta_content.append({
            "component": "span",
            "props": {"class": "text-caption text-medium-emphasis"},
            "text": author,
        })
    meta_content.extend([
        {"component": "VSpacer"},
        {"component": "span", "props": {"class": "text-caption text-medium-emphasis"}, "text": _clock_time(entry.get("published_at"), tz)},
    ])
    if link:
        meta_content.append({
            "component": "a",
            "props": {
                "href": link, "target": "_blank", "rel": "noopener noreferrer",
                "class": "text-caption text-decoration-none",
                "style": "color: rgb(var(--v-theme-primary));",
            },
            "text": "原帖 ↗",
        })

    card_children: list[dict] = [
        {"component": "div", "props": {"class": "d-flex align-center flex-wrap ga-2 mb-1"}, "content": meta_content},
        {"component": "div", "props": {"class": "mb-1"}, "content": [
            _title_link(entry.get("title") or "无标题", link),
        ]},
    ]
    body_nodes = _content_nodes(entry.get("content") or "", link)
    if body_nodes:
        card_children.append({
            "component": "div",
            "props": {"class": "d-flex flex-column ga-1 mt-1"},
            "content": body_nodes,
        })

    return {"component": "VListItem", "props": {"class": "px-1 py-1"}, "content": [
        {"component": "div", "props": {
            "class": "w-100 rounded-lg border pa-3",
            "style": f"background: rgb(var(--v-theme-surface)); border-left: 3px solid {accent} !important;",
        }, "content": card_children},
    ]}


def _source_distribution(entries: list[dict]) -> list[tuple[str, str, int]]:
    counts: dict[str, int] = {}
    labels: dict[str, str] = {}
    for entry in entries:
        base_id = entry.get("base_source_id") or str(entry.get("source_id") or "").split("#", 1)[0]
        if not base_id:
            continue
        counts[base_id] = counts.get(base_id, 0) + 1
        if base_id not in labels:
            labels[base_id] = _short_source_label(base_id, entry.get("source_title"))
    ranked = sorted(counts.items(), key=lambda item: -item[1])[:4]
    return [(base_id, labels[base_id], count) for base_id, count in ranked]


def _short_source_label(base_id: str, fallback_title: str | None = None) -> str:
    if base_id in _SHORT_SOURCE_LABELS:
        return _SHORT_SOURCE_LABELS[base_id]
    source = SOURCE_BY_ID.get(base_id)
    return str(fallback_title or (source.title if source else base_id))


def _content_nodes(content: str, original_link: str = "") -> list[dict]:
    cleaned_lines: list[str] = []
    for raw in str(content or "").splitlines():
        stripped = raw.strip()
        if not stripped or stripped == "引用":
            continue
        cleaned_lines.append(stripped)

    truncated = len(cleaned_lines) > MAX_CONTENT_LINES
    nodes: list[dict] = []
    for line in cleaned_lines[:MAX_CONTENT_LINES]:
        if len(line) > MAX_LINE_CHARS:
            line = line[:MAX_LINE_CHARS - 1].rstrip() + "…"
            truncated = True
        if line.startswith("> "):
            nodes.append({"component": "div", "props": {
                "class": "text-caption text-medium-emphasis pl-3 py-1 border-s",
                "style": "background: rgba(128, 128, 128, 0.06); border-radius: 0 4px 4px 0; line-height: 1.55; word-break: break-word;",
            }, "text": line[2:].strip()})
            continue
        if line.startswith("- "):
            nodes.append({"component": "div", "props": {
                "class": "text-body-2 text-medium-emphasis pl-2",
                "style": "line-height: 1.55; word-break: break-word;",
            }, "text": f"• {line[2:].strip()}"})
            continue
        match = _URL_LINE.match(line)
        if match and safe_content_link(match.group("url")):
            row = []
            if match.group("prefix").strip():
                row.append({"component": "span", "props": {"class": "text-body-2 text-medium-emphasis"}, "text": match.group("prefix").strip()})
            row.append(_inline_link(match.group("url"), match.group("url")))
            nodes.append({"component": "div", "props": {"class": "d-flex align-center flex-wrap ga-1"}, "content": row})
        else:
            nodes.append({"component": "div", "props": {
                "class": "text-body-2 text-medium-emphasis",
                "style": "white-space: pre-wrap; line-height: 1.55; word-break: break-word;",
            }, "text": line})

    if truncated:
        if original_link:
            nodes.append({"component": "a", "props": {
                "href": original_link, "target": "_blank", "rel": "noopener noreferrer",
                "class": "text-caption text-decoration-none mt-1",
                "style": "color: rgb(var(--v-theme-primary));",
            }, "text": "…查看完整原文 ↗"})
        else:
            nodes.append({"component": "div", "props": {
                "class": "text-caption text-medium-emphasis mt-1",
            }, "text": "…全文请点击标题查看原帖"})
    return nodes


def _title_link(title: str, safe_link: str) -> dict:
    if not safe_link:
        return {"component": "div", "props": {
            "class": "text-subtitle-1 font-weight-bold",
            "style": "line-height: 1.45; word-break: break-word;",
        }, "text": title}
    return {"component": "a", "props": {
        "href": safe_link, "target": "_blank", "rel": "noopener noreferrer",
        "class": "text-subtitle-1 font-weight-bold text-decoration-none d-block",
        "style": "color: rgb(var(--v-theme-on-surface)); line-height: 1.45; word-break: break-word;",
    }, "text": title}


def _inline_link(label: str, url: str) -> dict:
    link = safe_content_link(url)
    if not link:
        return {"component": "span", "props": {"class": "text-body-2"}, "text": label}
    return {"component": "a", "props": {
        "href": link, "target": "_blank", "rel": "noopener noreferrer",
        "class": "text-body-2 text-decoration-none",
        "style": "color: rgb(var(--v-theme-primary)); word-break: break-all;",
    }, "text": label}


def _source_link(label: str, url: str, color: str) -> dict:
    link = safe_content_link(url)
    if not link:
        return {"component": "span", "props": {"class": "text-caption text-medium-emphasis"}, "text": label}
    return {"component": "a", "props": {
        "href": link, "target": "_blank", "rel": "noopener noreferrer",
        "class": "text-caption text-decoration-none",
        "style": f"color: {_SOURCE_ACCENT_HEX.get(color, 'rgb(var(--v-theme-primary))')};",
    }, "text": f"{label} ↗"}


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


def _parse_local_dt(value, timezone_name: str) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(ZoneInfo(timezone_name))
    except Exception:
        return None


def _day_label(value, timezone_name: str, today_date) -> str:
    local = _parse_local_dt(value, timezone_name)
    if local is None:
        return "未知日期"
    d = local.date()
    if d == today_date:
        return f"今天 · {local:%m-%d}"
    if d == today_date - timedelta(days=1):
        return f"昨天 · {local:%m-%d}"
    return local.strftime("%Y-%m-%d") if d.year != today_date.year else local.strftime("%m-%d")


def _clock_time(value, timezone_name: str) -> str:
    local = _parse_local_dt(value, timezone_name)
    return local.strftime("%H:%M") if local is not None else "—"


def _time(value, timezone_name: str) -> str:
    local = _parse_local_dt(value, timezone_name)
    if local is None:
        return "—" if not value else str(value)[:16]
    return local.strftime("%m-%d %H:%M")
