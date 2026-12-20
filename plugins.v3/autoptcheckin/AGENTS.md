# PT 签到中心 V3（AutoPtCheckin）

完整 UI 细节、S6 迁移、S7 调度、通知、Custom 签到与存储契约见同目录 [REFERENCE.md](./REFERENCE.md)（按需查阅）；原生站点声明与历史校准见 [sites/native/AGENTS.md](./sites/native/AGENTS.md)。

## 核心边界
- **无审批旁路**：站点启用且勾选动作即可执行（校验真实能力、凭据、站点锁与已签去重）；旧 `verified`/`unlock_all_sites` 门控、旧 verifier 链（`verifiers/`、`core/verification.py`、`SignRunner.run/run_login`）与 UID 防串号已移除。
- **独立边界**：Registry 仅发现 `sites/native/`（含 `generic_sites.json` 声明）与 `integrations`（rousi/sunnypt）；不接管 `plugins.v2`；默认 `scheduler_enabled=false`；不加入论坛签到插件负责的站点（蜂巢/药丸），`yzyy` 保留在本插件。
- **必做新页回读**：任何提交动作后都必须尝试无条件新页面 GET 回读（页面动作站以落点页 stash 为回读证据）；提交响应不可替代回读，超时/异常不得自动重放动作。
- **统一结果六值**：对外/API/历史仅输出 `signed` / `login_ok` / `failed` / `pending` / `skipped` / `cancelled`（`signed` 无 reason 为新签、`already_signed` 为此前已签）；未知证据归 `pending` 并保留 `raw_status`，严禁猜成功或失败。
- **原生声明契约**：`generic_sites.json` 是唯一真源，必须显式声明 `protocol`（`nexus`/`form`/`api`/`get`/`page_action`/`login_only`），`api`/`get`/`form` 必填 `safe_read_path`；`signin_capable` 缺省 True（读取方须用 `getattr(..., True)`），`hook_implemented` 已删除。
- **CloakBrowser 线程隔离**：每站独立 actor 创建/操作/关闭浏览器，**禁止跨线程共享 Playwright 对象**；Cookie 双向同步仅限本次执行。
- **验证码重试边界**：每轮最多 `captcha_attempts`（默认 3）次，仅在回读 `unconfirmed` 且新页仍为未签到验证码表单时重新取图重试；异常/取消/已签/页面动作站/明确 `failed` 不重试。
- **站点特例**：`zhuque`/`52pt` 为 `signin_capable=False`（仅登录）；`hddolby` 挂 `login_notice` ⚠ 提醒但不强关登录轨；`reset_hour` 仅改重置前 `already` 的提示归属，不做时间门控。

## Vue 宿主与数据契约
- `get_render_mode()` 返回 `("vue", "dist/assets")`，`get_form()` 返回 `(None, defaults)`，`get_page()` 返回 `None`；联邦入口 `AutoPtCheckin` 共享宿主 Vue 3.5.13，不打包第二份 Vue/Vuetify。
- 前端源码在 `frontend.v3/autoptcheckin/`：`npm ci --ignore-scripts && npm run build` 直接输出到本目录 `dist/`；所有后端路由必须显式 `auth: bear`。
- 颜色与主题统一走 `frontend.v3/autoptcheckin/src/preview.css` 的 `--ptc-*` 变量并跟随宿主深浅/玻璃主题，禁止硬编码主题色；不将 `unconfirmed` 合并为失败；可见文案统一用「登录」（不用「模拟登录」）。
- 历史与图标存本地 SQLite（`PLUGIN_DATA_PATH/AutoPtCheckin/autoptcheckin.db`，WAL，历史保留 14 天）；轨道状态由 `core/state_store.py` 唯一写入 `track.state`；旧兼容层删除须满足 `REFERENCE.md` 中四项前置条件并先备份。
- 通知为纯文本分轨消息，不传 `parse_mode`；零执行且无明细/待办的轨道整条不发。

## 验证
- 离线回归：`PYTHONIOENCODING=utf-8 micromamba run -n mp-plugins-test python -m pytest tests/v3/autoptcheckin`
- 离线测试禁止包含真实 Cookie、Token 或发出真实站点请求；UI 改动须在宿主页面实测渲染与交互。
