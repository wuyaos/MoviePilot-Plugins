from ptnewswatch import PTNewsWatch


def test_v3_plugin_contract_and_render_mode():
    plugin = PTNewsWatch()
    assert getattr(plugin, "_super_inited", False) is True
    assert plugin.plugin_id == "PTNewsWatch"
    assert plugin.plugin_version == "1.1.1"
    assert plugin.plugin_icon.startswith("https://")
    assert plugin.get_render_mode() == ("vuetify", None)


def test_v3_api_returns_dict_envelopes():
    plugin = PTNewsWatch()
    plugin.init_plugin({"enabled": True, "cron": "30 */12 * * *"})
    status = plugin.api_status()
    assert isinstance(status, dict)
    assert status["success"] is True
    assert status["data"]["enabled"] is True
    assert status["data"]["cron"] == "30 */12 * * *"

    bad = plugin.api_source_run("nonexistent")
    assert bad == {"success": False, "message": "来源不存在", "data": None}


def test_v3_init_resets_onlyonce_and_registers_service(monkeypatch):
    plugin = PTNewsWatch()
    started = []
    monkeypatch.setattr(plugin, "_start_run", lambda filt="": started.append(filt) or True)
    plugin.init_plugin({
        "enabled": True,
        "onlyonce": True,
        "cron": "30 */12 * * *",
        "source_tjupt_digest_enabled": True,
    })
    assert plugin.config.onlyonce is False
    assert plugin._saved_configs[-1]["onlyonce"] is False
    assert started == [""]
    services = plugin.get_service()
    assert len(services) == 1
    assert services[0]["id"] == "PTNewsWatch"

def test_v3_api_reports_config_error_instead_of_busy():
    plugin = PTNewsWatch()
    plugin.init_plugin({
        "enabled": True,
        "source_tjupt_digest_enabled": True,
        "source_tjupt_digest_urls": "http://www.tjupt.org/v2/forum/t/15461",
    })
    resp = plugin.api_run()
    assert resp["success"] is False
    assert "配置错误" in resp["message"]
    assert "已有任务运行中" not in resp["message"]

    source_resp = plugin.api_source_run("tjupt_digest")
    assert source_resp["success"] is False
    assert "配置错误" in source_resp["message"]

def test_v3_init_migrates_legacy_fengchao_urls_and_saves_full_config():
    plugin = PTNewsWatch()
    plugin.init_plugin({
        "enabled": True,
        "cron": "30 */12 * * *",
        "source_fengchao_pt_enabled": True,
        "source_fengchao_pt_urls": "https://pting.club/boards/pt/rss.xml",
        "source_fengchao_invites_enabled": True,
        "source_fengchao_invites_urls": "https://fengchao.chat/boards/pt-invites",
    })
    assert plugin._config_error == ""
    assert plugin.config.source_fengchao_pt_urls == "https://fengchao.chat/boards/pt"
    assert len(plugin._saved_configs) == 1
    saved = plugin._saved_configs[-1]
    assert saved["source_fengchao_pt_urls"] == "https://fengchao.chat/boards/pt"
    assert "source_fengchao_invites_enabled" not in saved
    assert "source_fengchao_invites_urls" not in saved
    assert saved["enabled"] is True
    assert saved["cron"] == "30 */12 * * *"
    assert saved["source_fengchao_pt_enabled"] is True
    assert "source_tjupt_digest_urls" in saved
    assert "fengchao_cookie" in saved
