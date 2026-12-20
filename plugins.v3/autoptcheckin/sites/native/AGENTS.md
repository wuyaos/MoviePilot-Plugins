# AutoPtCheckin Native 站点声明契约

各历史批次（B1-6 / 全量 27 站 / B1-7 / B1-8 / C1–C7 / D1）的逐站校准对照表与审计史已归档于同目录 [REFERENCE.md](./REFERENCE.md)（按需查阅）；总执行契约见插件主 [AGENTS.md](../../AGENTS.md)。

## 声明硬契约
- **`generic_sites.json` 是通用站唯一真源**：旧生成脚本 `scripts/build_generic_sites.py` 已删除，直接手工维护本 JSON，严禁以旧脚本覆盖 `protocol`/`cloak_steps` 等字段。
- **显式 `protocol` 键**：每条 generic 声明必须显式声明 `protocol`（`nexus`/`form`/`api`/`get`/`page_action`/`login_only`），不再靠字段存在性推断执行器；`api`/`get`/`form` 必填 `safe_read_path`（缺失即报错）。
- **能力与元键**：`signin_capable` 缺省为 `True`，仅禁签站（如 `darkland`/`digitalcore`/`mteam`/`52pt`/`zhuque`）显式写 `False`；`hook_implemented` 与旧 `verified` 门控均已移除。
- **凭证与证据分离**：凭证维度为 `cookie` / `password` / `api_key`；证据维度为 `page_message` / `response_json`。
  - `page_message`：每个 XPath 须选中唯一消息节点；`RecordSpec.message` 为空时由 `NexusSignin` 回退简繁默认链（`use_default_message=False` 可关）；无证据保持 `unconfirmed`，不得从整页文本或表单消失推断成功。
  - `response_json`：按 `response_field` 精确匹配类型与值（`false` 不匹配 `0`、`true` 不匹配 `1`）；非字符串键使用 typed pairs（如 `[[0, "signed"]]`、`[[true, "signed"]]`），禁止在 Python dict 中混用相等的数值/布尔键。
- **安全前读与回读**：`pre_read_spec` 用于安全前读/只读核验，`signed_marker` 可用于安全前读与新页回读；动作响应（含页面 JSON）不得冒充新页面证据；副作用 GET/POST 与 API 动作至多执行一次，异常/取消后仍无条件安全回读，不重放动作。
- **不建议自动答题**：`chdbits`/`tjupt` 属答题类签到（误答有封号风险），`52pt` 签到入口已下线且公告禁脚本签到；已关闭站点（如 `hares`）保持移除。

## 离线测试边界
- 合成夹具须覆盖 JSON 精确类型/值、`signed_marker`、无证据保持 `unconfirmed`、异常/取消后不重放动作；离线通过不等于生产实测验收，禁止在测试中放置真实 Cookie/Token 或发真网请求。
