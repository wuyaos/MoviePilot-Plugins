# DownloadManagerLocal（下载中心 V3）

完整模块详解、配置键、API 路由、调度、事件与持久化 key 参考见同目录 [REFERENCE.md](./REFERENCE.md)（实际键数与路由以代码及 `tests/v3/downloadmanagerlocal/` 为准）。

## 架构与模块边界
- **六大有效模块**：转移做种（`modules/transfer/`，含做种校验）、命名补刀（`modules/rename/`）、站点标签（`modules/sitetag/`）、H&R 助手（`modules/hr/`）、自动删种（`modules/autoremove/`）、上传限速（`modules/uploadlimit/`）。
- **已停用/已移除**：`failcleanup_*`（`modules/failclean/` 仅保留不执行删除的兼容 stub）、速度监控（`modules/speed_*`）、IYUU 辅种（`modules/iyuu.py`）、旧 `rename_event_enabled`、旧 `fromtorrentpath` 均已移除，不得复活。
- **分层职责**：`__init__.py` 只保留 `_PluginBase` 契约与薄委托；`core/` 为生命周期/配置/调度骨架；`controller/handlers.py` 为 handler 唯一来源；`modules/` 承载业务逻辑。
- **前端单一源码**：源码在仓库级 `frontend.v3/downloadmanagerlocal/`（`Config.vue` 纯配置页、`Page.vue` 8 侧栏运行页、`api.js`），构建产物输出到本目录 `dist/`（联邦入口 `dist/assets/remoteEntry.js`，共享宿主 Vue/Vuetify）；本目录不保留 `frontend/`。

## 硬约束与踩坑
- **单一开关门控**：`utils/config.py::MODULE_SWITCHES` 为开关真源，统一经 `module_active(config, module)`（总开关 `enabled` AND 模块开关）判活，禁止散落手写判断。
- **配置键与重置联动**：`utils/config.py::PLUGIN_CONFIG_DEFAULTS` 为默认值真源；前端 `Config.vue` 顶部 `PANE_RESET_KEYS` 为「恢复默认」分组真源——新增配置键须同步登记两处并校验测试 `test_gating.py`。
- **H&R 保护闸门**：`modules/hr/guard.py::HrGuard().should_skip(...)` 是转移删源、自动删种、同步删除等全部破坏性路径的统一保护入口，不得绕过。
- **转移事务与重试**：目标确认完整后才允许删源；同一源种子自动重试上限 `MAX_TRANSFER_ATTEMPTS = 3`（回滚完成后 +1），手动 `/transfer_run` 清零重试；`from_path`/`to_path` 同空表示不做映射、仅填其一须拒绝（前后端同口径）。
- **上传限速契约**：`upload_limit_grace_minutes` 仅兼容保留、不再延迟纳管；公平分配器先减后增，失联/未知占用不得当零；逻辑零额度为底层最小正值（qB 1 bps / TR 1 KiB/s）；停用恢复走 CAS。
- **持久化向后兼容**：`model/state.py` 与各模块 `save_data` key（含 `<source_downloader>-<source_hash>`）不得直接改名或破坏格式，变更须先提供兼容读取 + 回归测试。
- **包内相对导入**：模块间一律使用相对导入（如 `..hr.guard`、`...model`），不假设源码预装在 `app.plugins.downloadmanagerlocal`。
- **路由与鉴权**：所有 API 路由须保持 `auth="bear"`；本地 V3 调试 reload 路径用类名 `POST /api/v1/plugin/reload/DownloadManagerLocal`。
- **后台线程与观测模式**：改 `modules/transfer/recheck.py` 须保持退出事件与锁语义；`migration_observe_only` 为真时自动删种只预览不写下载器。

## 验证
- 离线回归：`PYTHONIOENCODING=utf-8 micromamba run -n mp-plugins-test python -m pytest tests/v3/downloadmanagerlocal/ -q`
- 语法自检：`micromamba run -n base python -c "import ast; ast.parse(open('<file>').read())"`
- 前端构建：`cd frontend.v3/downloadmanagerlocal && npm run build`（验证生成 `dist/assets/remoteEntry.js`）
- 写入类测试（删种/重命名/标签/限速）一律使用 fake/mock，禁止连接真实下载器；发版同步 `__init__.py::plugin_version` 与 `package.v3.json`（目录内无 `plugin.json`）。
