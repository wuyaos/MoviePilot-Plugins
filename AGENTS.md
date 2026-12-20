# MoviePilot-Plugins：MoviePilot V2 / V3 自用插件仓库

## 目录地图
- `plugins.v2/`、`package.v2.json`、`frontend.v2/`：V2 插件源码、市场元数据登记与 Vue 前端源码
- `plugins.v3/`、`package.v3.json`、`frontend.v3/`：V3 插件源码、市场元数据登记与 Vue 联邦组件前端源码
- `icons/`：插件统一图标目录（`200×200` PNG RGBA）
- `scripts/`：部署与辅助脚本（含 `deploy_plugin_qnap.py`）
- `tests/`：离线回归测试；`docs/mp-local-debug.md`：V3 本地调试实例完整规范

## 开发与校验规范
- **插件结构**：每个插件目录须含 `__init__.py` 与局部 `AGENTS.md`（实际插件清单以目录和 `package.v2.json`/`package.v3.json` 为准，不在本文重复罗列）。
- **插件解耦**：插件间协作走 `EventType.PluginAction`，避免硬依赖其他插件模块。
- **版本三处同步**：修改插件版本时，同步更新 `__init__.py` 的 `plugin_version`、对应 `package.v2.json` 或 `package.v3.json` 的 `version` 与 `history` 顶部条目。
- **JSON 校验**：改动 `package.v2.json` / `package.v3.json` 后立即校验，禁止带病提交：
  - `micromamba run -n base python -m json.tool package.v2.json >/dev/null`
  - `micromamba run -n base python -m json.tool package.v3.json >/dev/null`
- **Python 语法校验**：提交前校验修改文件（禁止用 Windows Store 占位 `python3`）：
  - `micromamba run -n base python -c "import ast; ast.parse(open('<file>').read())"`
- **图标规范**：放根目录 `icons/`，PNG + RGBA 透明背景，固定 `200×200` 画布；主体居中且有效区域约 `160×160`（四周留 ~20px 安全边距），保持原比例不拉伸。

## 调试与部署命令
- **V3 本地调试实例**：后端 `http://127.0.0.1:17430`、前端 `17431`，启动/鉴权/部署/reload 见 [docs/mp-local-debug.md](docs/mp-local-debug.md)。
- **常规本地实例重载**：`curl -sS http://127.0.0.1:7300/api/v1/plugin/reload/<PluginClassName> -H "X-API-KEY: <key>"`（reload ID 取插件类名）。
- **V3 容器加载路径坑**：容器真实加载路径为 `/app/app/plugins/<lower(id)>`；`/config/plugins/<id>` 不在加载路径，手工写入会造成「安装成功但跑旧码」的孤儿状态。
- **QNAP 一条龙部署**：`micromamba run -n base python -X utf8 scripts/deploy_plugin_qnap.py <plugins.v3|plugins.v2>/<plugin_dir>`（API key 从 qnap 宿主 `<v3 config>/.mp_api_key` 读取，严禁提交密钥）。

## 提交红线（多会话并发保护）
- **仅允许显式路径暂存**：`git add <path>...`；**严禁 `git add -A`、`git add .`、`git commit -a`**（本仓常有多会话并发修改，全量暂存曾把无关插件改动混入提交 `20094ffd`）。
- 提交前用 `git status --short` 核对暂存集；发现混入他人改动用 `git restore --staged <path>` 移出；跨插件改动拆为独立提交。
