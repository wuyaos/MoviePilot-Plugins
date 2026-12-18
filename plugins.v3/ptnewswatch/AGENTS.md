# PTNewsWatch（V3）

MoviePilot V3 专用的 PT 论坛/版块 API/Atom 动态汇总插件（自 V2 v0.2.0 迁移，V2 索引已标记 `v3: false`）。

## 职责
- 汇总 PTerClub、TJUPT 论坛主题页，蜂巢新版（`fengchao.chat`）版块帖子 API，以及药丸 Atom 新消息。
- 论坛主题页同时兼容传统 NexusPHP HTML 与 TJUPT V2 论坛 SPA/JSON API（自动识别 `/v2/forum/t/<id>`、`/v2/forum/p/<pid>` 以及旧 `forums.php?action=viewtopic&topicid=...` 的 301 重定向）。
- 蜂巢新版接入 `GET https://fengchao.chat/api/boards/<slug>/posts?sort=new`，自动过滤 `pinScope == "GLOBAL"` 跨版全局置顶与 `boardSlug` 不符的跨版条目，保留本版块正常帖子与 `ZONE` 置顶，并将 Markdown 摘要规范化为可读纯文本。
- 旧蜂巢地址（`pting.club/boards/<slug>`、`pting.club/boards/<slug>/rss.xml`、`fengchao.chat/boards/<slug>/rss.xml`）与历史水位（`https://pting.club/posts/<slug>`）自动幂等迁移为 `fengchao.chat`，避免升级后配置报错或重复推送。
- 每个来源模板支持一行一个 URL；URL 实例独立去重、水位、错误和最近消息，同站实例只共享认证。
- 首次成功运行固定推送最近消息并建立 seen 基线；后续只通知未见 entry ID，通知条数受单来源上限控制。
- UI 沿用宿主 Vuetify 渲染（`get_render_mode()` 返回 `("vuetify", None)`），数据页使用紧凑资讯列表，标题链接原帖，所有时间按 `settings.TZ` 展示。

## 与 V2 的差异
- 宿主接口全部走 V3 SDK：`app.sdk.plugin._PluginBase`、`app.sdk.config.settings`、`app.sdk.logging.logger`、`app.db.oper.SiteOper`、`app.schemas.NotificationType`。
- 类属性显式声明 `plugin_id = "PTNewsWatch"`，完整 HTTPS `plugin_icon` URL，`__init__` 必须先调 `super().__init__()`。
- API 端点使用相对路径并返回 `{"success", "message", "data"}` dict envelope。
- CookieCloud 采用 V3 原生解密（`app.sdk.config.settings` + `app.sdk.utilities.CryptoJsUtils` + `app.sdk.network.RequestUtils`），不依赖旧版 `CookieCloudHelper`。
- 新增 TJUPT V2 论坛 JSON API 抓取与 BBCode 文本规范化，保留 `{source_id}:{post_id}` entry_id 口径，与历史 seen 基线无缝兼容。
- 蜂巢迁移至新版 `fengchao.chat` 版块 JSON API，新增 `fengchao_cookie`（手工优先，空值 CookieCloud 自动补取，401/登录跳转自动续期一次并回写完整配置）以及旧 `pting.club` URL 与水位自动迁移。

## 目录
- `__init__.py`：MoviePilot V3 生命周期、旧配置自动迁移回写、调度/API/UI 委托。
- `core/config.py`：平铺配置模型（含 `fengchao_cookie`、`invites_cookie`）、旧蜂巢 URL 幂等迁移（`migrate_source_urls`）与完整序列化。
- `core/models.py`：来源（含 `FENGCHAO_BOARD` 与 `FENGCHAO_COOKIE`）、消息、抓取结果和运行结果模型。
- `core/source_registry.py`：内置来源模板注册表（蜂巢默认指向 `https://fengchao.chat/boards/pt` 与 `pt-invites`）。
- `core/source_instances.py`：多行 URL 校验、去重和稳定运行实例 ID。
- `core/url_utils.py`：HTTPS、域名、同源跳转和内容链接安全校验。
- `core/auth/`：V3 MP 站点 Cookie（`SiteOper`）、V3 CookieCloud 自解密、蜂巢/药丸 Cookie 解析与失效续期（`resolve_fengchao_cookie`、`resolve_invites_cookie`、`refresh_site_cookie`）。
- `core/fetchers/`：RSS/Atom（`feed.py`）、蜂巢新版版块 JSON API（`fengchao_board.py`）、NexusPHP HTML 与 TJUPT V2 论坛 JSON API（`nexus_topic.py`）网络抓取。
- `core/parsers/`：Feed（`feed.py`）、HTML/BBCode/Markdown 正文规范化（`content.py`）、蜂巢版块帖子解析（`fengchao_board.py`）、NexusPHP HTML 与 TJUPT V2 帖子纯解析（`nexus_topic.py`）。
- `core/state.py`：PluginData 水位、seen（含历史 `pting.club/posts/<slug>` 自动归一化去重）、时间轴和最近运行摘要。
- `core/engine.py`：多来源隔离编排、蜂巢 Cookie 自动补取与 401 单次续期重试、首次基线。
- `ui/`：配置页和数据页（宿主 Vuetify JSON）。

## 约束
- Cookie 不进入日志、通知、历史、页面或 API。
- PTerClub/TJUPT 只使用 MoviePilot 站点 Cookie+UA；不保存手工 Cookie。
- 蜂巢新版（`fengchao.chat`）手工 `fengchao_cookie` 优先；为空时 CookieCloud 精确匹配 `fengchao.chat` 并完整回写配置；遇 401/跳转 `/login`/HTML 登录页时自动通过 CookieCloud 刷新一次，若返回值与旧值一致则不再重试。
- 药丸 Atom 手工 `invites_cookie` 优先；为空时 CookieCloud 精确匹配 `invites.fun` 并完整回写配置。
- 来源失败不得推进该 URL 实例的 seen/watermark，也不得阻断同组或其他来源。
- 携带 Cookie 的来源、API 请求和分页/重定向必须保持 HTTPS、受信域名与同源边界。
- 配置控件使用平铺 model key，禁止点号嵌套。
- 真实调试只 GET，不发帖、不回帖、不修改论坛。
- 测试位于 `tests/v3/ptnewswatch/`；版本变更同步 `plugin_version` 与根 `package.v3.json`。
