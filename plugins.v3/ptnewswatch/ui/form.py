"""PTNewsWatch 配置页。"""
from __future__ import annotations

from typing import Any

from ..core.config import PluginConfig
from ..core.models import SourceAuthMode, SourceKind
from ..core.source_registry import SOURCES

SOURCE_COLORS: dict[str, str] = {
    "pter_digest": "blue-grey",
    "tjupt_digest": "indigo",
    "fengchao_pt": "amber",
    "fengchao_invites": "orange",
    "invites_pt_fy": "purple",
}

_SOURCE_ICONS: dict[str, str] = {
    "pter_digest": "mdi-cloud-outline",
    "tjupt_digest": "mdi-school-outline",
    "fengchao_pt": "mdi-beehive-outline",
    "fengchao_invites": "mdi-email-fast-outline",
    "invites_pt_fy": "mdi-pill",
}

_KIND_LABELS: dict[SourceKind, str] = {
    SourceKind.NEXUS_TOPIC: "论坛主题",
    SourceKind.FENGCHAO_BOARD: "蜂巢版块",
    SourceKind.ATOM: "Atom",
    SourceKind.RSS: "RSS",
}


def source_color(source_id: str) -> str:
    return SOURCE_COLORS.get(source_id, "primary")


def build_form(config: PluginConfig, config_error: str = "") -> tuple[list[dict], dict[str, Any]]:
    source_cards = [
        {"component": "VCol", "props": {"cols": 12, "md": 6, "class": "d-flex"}, "content": [_source_card(source, config)]}
        for source in SOURCES
    ]
    content: list[dict] = []
    if config_error:
        content.append({"component": "VAlert", "props": {
            "type": "error", "variant": "tonal", "density": "compact", "class": "mb-3",
            "text": config_error,
        }})
    content.extend([
        _global_card(),
        _credentials_card(),
        {"component": "div", "props": {"class": "text-subtitle-1 font-weight-medium mb-2"}, "text": "监控来源"},
        {"component": "VRow", "props": {"class": "mb-1"}, "content": source_cards},
    ])
    return ([{"component": "VForm", "content": content}], config.to_dict())


def _global_card() -> dict:
    return {"component": "VCard", "props": {"variant": "outlined", "class": "mb-3"}, "content": [
        {"component": "VCardTitle", "props": {"class": "d-flex align-center text-subtitle-1 py-2"}, "content": [
            {"component": "VIcon", "props": {"class": "mr-2", "size": "small", "color": "primary"}, "text": "mdi-cog-outline"},
            {"component": "span", "text": "通用设置"},
        ]},
        {"component": "VDivider"},
        {"component": "VCardText", "props": {"class": "pa-3"}, "content": [
            {"component": "VRow", "props": {"class": "mb-1"}, "content": [
                _col(3, _switch("enabled", "启用插件", color="primary", hide_details=True), sm=6),
                _col(3, _switch("notify", "开启通知", color="info", hide_details=True), sm=6),
                _col(3, _switch("use_proxy", "使用系统代理", color="teal", hide_details=True), sm=6),
                _col(3, _switch("onlyonce", "立即检查一次", color="warning", hide_details=True), sm=6),
            ]},
            {"component": "VRow", "content": [
                _col(6, _text("cron", "检查周期", "30 */12 * * *", "默认每天 00:30、12:30")),
                _col(3, _number("history_days", "资讯保留天数", 1)),
                _col(3, _number("max_entries_per_source", "单来源最大通知条数", 1, "同一来源的多个地址共享此上限")),
            ]},
            {"component": "VAlert", "props": {
                "type": "info", "variant": "tonal", "density": "compact",
                "text": "首次成功检查会推送最近消息并建基线，推送数量受单来源上限约束。",
            }},
        ]},
    ]}


def _credentials_card() -> dict:
    return {"component": "VCard", "props": {"variant": "outlined", "class": "mb-3"}, "content": [
        {"component": "VCardTitle", "props": {"class": "d-flex align-center text-subtitle-1 py-2"}, "content": [
            {"component": "VIcon", "props": {"class": "mr-2", "size": "small", "color": "amber"}, "text": "mdi-key-variant"},
            {"component": "span", "text": "站点凭据"},
        ]},
        {"component": "VDivider"},
        {"component": "VCardText", "props": {"class": "pa-3"}, "content": [
            {"component": "VRow", "content": [
                _col(6, _text(
                    "fengchao_cookie", "蜂巢 Cookie", "留空自动从 CookieCloud 获取",
                    password=True, hide_details=True,
                )),
                _col(6, _text(
                    "invites_cookie", "药丸 Cookie", "留空自动从 CookieCloud 获取",
                    password=True, hide_details=True,
                )),
            ]},
            {"component": "div", "props": {"class": "text-caption text-medium-emphasis mt-2"}, "text": (
                "Cookie 仅用于请求，不进入日志、通知或数据页；留空自动从 CookieCloud 匹配并回写；"
                "PTerClub / TJUPT 自动复用 MoviePilot 站点管理 Cookie 与 UA。"
            )},
        ]},
    ]}


def _source_card(source, config: PluginConfig) -> dict:
    auth_text = {
        SourceAuthMode.FENGCHAO_COOKIE: "使用上方蜂巢 Cookie（留空走 CookieCloud）",
        SourceAuthMode.INVITES_COOKIE: "使用上方药丸 Cookie（留空走 CookieCloud）",
        SourceAuthMode.MP_SITE_COOKIE: f"复用站点管理 {source.site_domain} Cookie 与 UA",
        SourceAuthMode.PUBLIC: "公开 Feed，无需 Cookie",
    }[source.auth_mode]
    kind_label = _KIND_LABELS[source.kind]
    urls_model = f"source_{source.source_id}_urls"
    urls = config.source_urls_text(source.source_id)
    count = len([line for line in urls.splitlines() if line.strip()])
    hint = (
        f"仅允许 fengchao.chat/boards/<slug>；最多10个。当前 {count} 个。"
        if source.kind == SourceKind.FENGCHAO_BOARD
        else f"仅允许 {source.site_domain} 的 HTTPS 地址；最多10个。当前 {count} 个。"
    )
    color = source_color(source.source_id)
    return {"component": "VCard", "props": {"variant": "outlined", "class": "h-100 w-100"}, "content": [
        {"component": "VCardTitle", "props": {"class": "d-flex align-center flex-wrap ga-2 text-subtitle-1 py-2"}, "content": [
            {"component": "VIcon", "props": {"size": "small", "color": color}, "text": _icon(source.source_id)},
            {"component": "span", "text": source.title},
            {"component": "VChip", "props": {"size": "x-small", "variant": "tonal", "color": color}, "text": kind_label},
            {"component": "VSpacer"},
            _switch(f"source_{source.source_id}_enabled", "启用", color="primary", hide_details=True),
        ]},
        {"component": "VCardSubtitle", "props": {"class": "pb-2"}, "text": auth_text},
        {"component": "VDivider"},
        {"component": "VCardText", "props": {"class": "pa-3"}, "content": [
            {"component": "VTextarea", "props": {
                "model": urls_model, "label": "来源地址（每行一个）", "rows": 2,
                "auto-grow": True, "density": "compact", "variant": "outlined",
                "hint": hint, "persistent-hint": True,
            }},
        ]},
    ]}


def _col(md: int, component: dict, *, sm: int | None = None) -> dict:
    props: dict[str, Any] = {"cols": 12}
    if sm is not None:
        props["sm"] = sm
    props["md"] = md
    return {"component": "VCol", "props": props, "content": [component]}


def _switch(model: str, label: str, *, color: str = "primary", hint: str = "", hide_details: bool = False) -> dict:
    props: dict[str, Any] = {"model": model, "label": label, "color": color, "density": "compact"}
    if hint:
        props.update({"hint": hint, "persistent-hint": True})
    if hide_details:
        props["hide-details"] = True
    return {"component": "VSwitch", "props": props}


def _text(
    model: str,
    label: str,
    placeholder: str = "",
    hint: str = "",
    *,
    password: bool = False,
    hide_details: bool = False,
) -> dict:
    props: dict[str, Any] = {
        "model": model, "label": label, "placeholder": placeholder,
        "clearable": True, "density": "compact",
    }
    if password:
        props["type"] = "password"
    if hint:
        props.update({"hint": hint, "persistent-hint": True})
    if hide_details:
        props["hide-details"] = True
    return {"component": "VTextField", "props": props}


def _number(model: str, label: str, minimum: int, hint: str = "") -> dict:
    props: dict[str, Any] = {"model": model, "label": label, "type": "number", "min": minimum, "density": "compact"}
    if hint:
        props.update({"hint": hint, "persistent-hint": True})
    return {"component": "VTextField", "props": props}


def _icon(source_id: str) -> str:
    return _SOURCE_ICONS.get(source_id, "mdi-rss")
