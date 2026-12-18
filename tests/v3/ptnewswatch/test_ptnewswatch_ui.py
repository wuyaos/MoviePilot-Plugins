from ptnewswatch.core.config import PluginConfig
from ptnewswatch.ui.form import build_form
from ptnewswatch.ui.page import build_page


def walk(node):
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from walk(value)
    elif isinstance(node, list):
        for item in node:
            yield from walk(item)


def texts(node):
    return [item.get("text") for item in walk(node) if isinstance(item.get("text"), str)]


def test_form_credentials_card_flat_models_without_duplicates_and_source_chips():
    form, model = build_form(PluginConfig(), config_error="示例配置错误")
    nodes = list(walk(form))
    model_list = [(node.get("props") or {}).get("model") for node in nodes if (node.get("props") or {}).get("model")]
    models = set(model_list)
    components = {node.get("component") for node in nodes}
    labels = {(node.get("props") or {}).get("label") for node in nodes}
    form_text = texts(form)

    # 顶层错误提示
    error_alerts = [
        n for n in nodes
        if n.get("component") == "VAlert" and (n.get("props") or {}).get("type") == "error"
    ]
    assert len(error_alerts) == 1
    assert error_alerts[0]["props"]["text"] == "示例配置错误"

    # 平铺模型无点号且无重复绑定
    assert all("." not in key for key in model_list)
    assert len(model_list) == len(models)

    # 凭据卡包含蜂巢和药丸 Cookie 且为 password 输入
    assert "fengchao_cookie" in models
    assert "invites_cookie" in models
    assert "站点凭据" in form_text
    assert "监控来源" in form_text
    cookie_fields = [
        n for n in nodes
        if (n.get("props") or {}).get("model") in {"fengchao_cookie", "invites_cookie"}
    ]
    assert len(cookie_fields) == 2
    assert all(n["props"].get("type") == "password" for n in cookie_fields)
    assert {n["props"].get("label") for n in cookie_fields} == {"蜂巢 Cookie", "药丸 Cookie"}

    # 4 个通用开关语义色与 hide-details
    switches = {
        (n.get("props") or {}).get("model"): n["props"]
        for n in nodes if n.get("component") == "VSwitch"
    }
    assert switches["enabled"]["color"] == "primary"
    assert switches["notify"]["color"] == "info"
    assert switches["use_proxy"]["color"] == "teal"
    assert switches["onlyonce"]["color"] == "warning"
    for key in ("enabled", "notify", "use_proxy", "onlyonce"):
        assert switches[key].get("hide-details") is True

    # 来源卡片协议 Chip 与蜂巢地址 hint
    chip_texts = {n.get("text") for n in nodes if n.get("component") == "VChip"}
    assert {"论坛主题", "蜂巢版块", "Atom"}.issubset(chip_texts)
    fengchao_textarea = next(
        n for n in nodes
        if n.get("component") == "VTextarea" and n["props"].get("model") == "source_fengchao_pt_urls"
    )
    assert fengchao_textarea["props"]["rows"] == 2
    assert "fengchao.chat/boards/<slug>" in fengchao_textarea["props"]["hint"]

    # 关键模型与已移除旧字段
    assert "source_pter_digest_enabled" in models
    assert "source_pter_digest_urls" in models
    assert "source_invites_pt_fy_enabled" in models
    assert "first_run_push_recent" not in models
    assert "first_run_push_recent" not in model
    assert "VTextarea" in components
    assert model["source_pter_digest_enabled"] is False
    assert model["source_invites_pt_fy_enabled"] is False
    assert model["cron"] == "30 */12 * * *"
    assert "资讯保留天数" in labels


def test_page_overview_kpi_timeline_truncation_safe_links_and_scroll():
    config = PluginConfig.from_dict({"source_fengchao_pt_enabled": True})
    long_content = "\n".join([
        "第一段",
        "> 引用内容",
        "- 列表项",
        "详情 https://example.com/detail",
        *[f"正文第 {idx} 行" for idx in range(5, 16)],
    ])
    state = {
        "last_run": {
            "time": "2026-08-19T12:00:00Z", "new_count": 2,
            "notification_sent": True,
        },
        "sources": {"fengchao_pt": {
            "last_success_at": "2026-08-19T12:00:00Z", "seen_entry_ids": ["1", "2"],
            "last_new_count": 2, "last_error": "",
        }},
        "recent_entries": [
            {
                "source_id": "fengchao_pt", "base_source_id": "fengchao_pt",
                "source_title": "蜂巢 · PT生态", "entry_id": "1", "title": "可点击标题", "author": "Alice",
                "content": long_content,
                "link": "https://e/1", "published_at": "2026-08-19T12:00:00Z",
            },
            {
                "source_id": "fengchao_pt", "base_source_id": "fengchao_pt",
                "source_title": "蜂巢 · PT生态", "entry_id": "2", "title": "不安全链接条目", "author": "",
                "content": "普通内容",
                "link": "javascript:alert(1)", "published_at": "2026-08-19T11:00:00Z",
            },
        ],
        "history": [{"time": "2026-08-19T11:00:00Z"}],
    }
    page = build_page(state, "Asia/Shanghai", config=config)
    nodes = list(walk(page))
    components = {node.get("component") for node in nodes}
    assert "VTimeline" not in components
    assert "VTimelineItem" not in components
    assert "VList" in components
    assert "VTable" not in components
    assert "VDataTable" not in components

    scroll_styles = [str((node.get("props") or {}).get("style") or "") for node in nodes]
    assert any(
        "max-height: 640px" in style and "overflow-y: auto" in style and "overscroll-behavior: contain" in style
        for style in scroll_styles
    )
    assert not any("max-height: 420px" in style for style in scroll_styles)

    # 运行概览 KPI 语义色
    overview_nodes = list(walk(page[0]))
    assert any(n.get("text") == "1" and "text-success" in str((n.get("props") or {}).get("class") or "") for n in overview_nodes)
    assert any(n.get("text") == "0" and "text-medium-emphasis" in str((n.get("props") or {}).get("class") or "") for n in overview_nodes)
    assert any(n.get("text") == "2" and "text-primary" in str((n.get("props") or {}).get("class") or "") for n in overview_nodes)
    assert any(n.get("text") == "已发送" and "text-success" in str((n.get("props") or {}).get("class") or "") for n in overview_nodes)

    # 安全外链校验
    linked = next(node for node in nodes if node.get("text") == "可点击标题")
    assert linked["props"]["href"] == "https://e/1"
    assert linked["props"]["target"] == "_blank"
    assert linked["props"]["rel"] == "noopener noreferrer"
    assert "text-subtitle-1" in linked["props"]["class"]
    assert "white-space: normal" in linked["props"]["style"]

    unsafe_title = next(node for node in nodes if node.get("text") == "不安全链接条目")
    assert unsafe_title["component"] == "span"
    assert "href" not in (unsafe_title.get("props") or {})

    detail_link = next(node for node in nodes if node.get("text") == "https://example.com/detail")
    assert detail_link["props"]["href"] == "https://example.com/detail"
    assert detail_link["props"]["rel"] == "noopener noreferrer"

    page_text = texts(page)
    assert "运行历史" not in page_text
    assert "—" not in texts(page[2])
    assert "08-19 20:00" in page_text
    assert "Alice" in page_text
    assert "蜂巢 · PT生态 2" in page_text
    assert "第一段" in page_text
    assert "引用内容" in page_text
    assert "> 引用内容" not in page_text
    assert "• 列表项" in page_text
    assert any("border-s" in str((node.get("props") or {}).get("class") or "") for node in nodes)
    # 超过 12 行截断提示
    assert "正文第 12 行" in page_text
    assert "正文第 13 行" not in page_text
    assert "…全文请点击标题查看原帖" in page_text


def test_page_source_health_enabled_tiles_board_and_v2_labels_and_collapsed_disabled():
    config = PluginConfig.from_dict({
        "source_tjupt_digest_enabled": True,
        "source_tjupt_digest_urls": "https://www.tjupt.org/v2/forum/t/15461\nhttps://www.tjupt.org/v2/forum/p/242484",
        "source_fengchao_pt_enabled": True,
        "source_fengchao_invites_enabled": True,
    })
    state = {"sources": {
        "fengchao_pt": {"last_success_at": "2026-08-19T11:00:00Z", "last_error": ""},
        "fengchao_invites": {"last_success_at": "", "last_error": "连接超时"},
    }}
    page = build_page(state, "Asia/Shanghai", config=config)
    health_card = page[1]
    health_nodes = list(walk(health_card))
    health_text = texts(health_card)

    # 来源状态卡无卡片套卡片（仅外层 1 张 VCard）
    assert sum(1 for n in health_nodes if n.get("component") == "VCard") == 1

    # 启用状态块标签与外链
    assert "待检查" in health_text
    assert "正常" in health_text
    assert "异常" in health_text
    assert "连接超时" in health_text
    assert "topicid=15461" in health_text
    assert "pid=242484" in health_text
    assert "board=pt" in health_text
    assert "board=pt-invites" in health_text

    board_link = next(n for n in health_nodes if n.get("text") == "board=pt")
    assert board_link["props"]["href"] == "https://fengchao.chat/boards/pt"
    assert board_link["props"]["target"] == "_blank"
    assert board_link["props"]["rel"] == "noopener noreferrer"

    # 未启用来源折叠到底部紧凑一行
    assert "未启用" in health_text
    disabled_chips = [
        n.get("text") for n in health_nodes
        if n.get("component") == "VChip" and (n.get("props") or {}).get("color") == "grey"
    ]
    assert "PTerClub 动态汇总帖" in disabled_chips
    assert "药丸 · PT_FY 标签活动" in disabled_chips

    # 异常数 > 0 时概览卡标红
    overview_nodes = list(walk(page[0]))
    assert any(n.get("text") == "1" and "text-error" in str((n.get("props") or {}).get("class") or "") for n in overview_nodes)


def test_page_shows_empty_enabled_hint_when_all_sources_disabled():
    page = build_page({}, "Asia/Shanghai", config=PluginConfig())
    health_text = texts(page[1])
    assert "暂无已启用来源，请前往配置页开启" in health_text
    assert "未启用" in health_text
