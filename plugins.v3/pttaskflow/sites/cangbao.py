"""藏宝阁（2026-12 新架构 JSON REST API）：月度任务领取、群聊喊话。"""
import json
import time

from ..core.models import TaskResult
from ..core.shoutbox import ChatRow, Direction, Observation, ShoutboxProfile
from ..core.site import Site
from ..core.task import ActionTask, Chat, TaskType


class CangbaoMonthlyClaimAction:
    """检查并领取新站月度任务奖励（魔力 / 邀请名额 / 月度全勤徽章）。"""

    def execute(self, site) -> TaskResult:
        status_resp = site.get("/api/me/roles-tasks")
        if not status_resp:
            return TaskResult.fail(site.request_error or "月度任务状态请求失败")
        try:
            payload = status_resp.json()
        except Exception:
            return TaskResult.fail("月度任务状态响应不是 JSON")
        if not payload.get("ok"):
            return TaskResult.fail(str(payload.get("error") or "月度任务状态读取失败"))
        monthly = ((payload.get("data") or {}).get("monthly") or {})
        reward = monthly.get("reward") or {}
        bonus_claimable = float(reward.get("bonus_claimable") or 0)
        invite_claimable = bool(reward.get("invite_claimable"))
        badge_claimable = bool(reward.get("badge_claimable"))
        if bonus_claimable <= 0 and not invite_claimable and not badge_claimable:
            month = monthly.get("month") or ""
            percent = monthly.get("percent")
            suffix = f"（{month} {percent}%）" if month and percent is not None else ""
            return TaskResult.idempotent(f"当前无可领月度奖励{suffix}")

        claim_resp = site.post_web("/api/me/monthly-tasks/claim", json={})
        if claim_resp is None:
            return TaskResult.fail(site.request_error or "月度任务领取请求失败")
        try:
            claim_payload = claim_resp.json()
        except Exception:
            if claim_resp.status_code >= 400:
                return TaskResult.fail(f"HTTP {claim_resp.status_code}")
            return TaskResult.fail("月度任务领取响应不是 JSON")
        if claim_resp.status_code >= 400:
            err = str(claim_payload.get("error") or f"HTTP {claim_resp.status_code}")
            if claim_resp.status_code == 401:
                return TaskResult.fail(f"{err}（请更新藏宝阁新站 Cookie）")
            return TaskResult.fail(err)
        if not claim_payload.get("ok"):
            err = str(claim_payload.get("error") or "月度任务领取失败")
            if any(term in err for term in ("已领", "无可领", "没有可领")):
                return TaskResult.idempotent(err)
            return TaskResult.business(err)
        data = claim_payload.get("data") or {}
        parts = []
        rewards = []
        bonus = data.get("bonus")
        if bonus:
            parts.append(f"魔力 +{bonus}")
            rewards.append({
                "type": "魔力值", "description": f"月度任务奖励魔力 +{bonus}",
                "amount": str(bonus), "unit": "魔力", "is_negative": False,
            })
        if data.get("invite"):
            parts.append("邀请名额 +1")
        if data.get("badge"):
            parts.append("月度全勤徽章")
        return TaskResult.ok("已领取：" + "，".join(parts) if parts else "月度任务奖励已领取",
                             rewards=rewards)


class Cangbao(Site):
    site_name = "藏宝阁"
    domain = "cangbao.ge"
    message_interval = 60
    shoutbox = ShoutboxProfile(
        path="/api/shoutbox",
        direction=Direction.BOTH,
        window_size=20,
        is_feedback=lambda row, username: "系统:" in row.text and f"@{username}" in row.text,
        message_terms=lambda message: ["阁主", message.split("，")[-1]],
        confirmation_wait_seconds=2,
    )
    tasks = [
        # 新架构已下线老站 /ajax.php claimTask，改为月度任务奖励领取。
        ActionTask("monthly_claim", CangbaoMonthlyClaimAction(),
                   label="月度任务领取", task_type=TaskType.CLAIM),
        # 新站群聊目前未见系统自动奖励反馈，默认开关保持关闭，按需在 UI 开启。
        Chat(messages=["阁主，求上传", "阁主，求魔力"]),
    ]

    def _build_session(self, use_proxy):
        session = super()._build_session(use_proxy)
        token = str(self.site_info.get("apikey") or self.site_info.get("token") or "").strip()
        if token:
            session.headers.update({"Authorization": f"Bearer {token}"})
        return session

    def get_username(self):
        username = super().get_username()
        if username:
            return username
        response = self.get("/api/me")
        if not response:
            return None
        try:
            payload = response.json()
        except Exception:
            return None
        user = ((payload.get("data") or {}).get("user") or {})
        return user.get("username") or None

    def send_message(self, message: str) -> TaskResult:
        response = self.post("/api/shoutbox", json={"text": message})
        if not response:
            return TaskResult.fail(self.request_error or "藏宝阁喊话请求失败")
        try:
            payload = response.json()
        except Exception:
            return TaskResult.fail("藏宝阁喊话响应不是 JSON")
        if payload.get("ok"):
            return TaskResult.ok("消息已发送")
        error = str(payload.get("error") or "喊话失败")
        return TaskResult.business(error)

    def post_web(self, path: str, json=None):
        """仅使用网页会话 Cookie 发送 POST（移除 Authorization，避免服务端按 API Token 拒收）。"""
        self.request_error = ""
        url = path if path.startswith(("http://", "https://")) else f"{self.url}{path}"
        headers = {"Authorization": None, "Origin": self.url}
        try:
            return self.session.request("POST", url, json=json, headers=headers, timeout=15)
        except Exception as error:
            self.request_error = f"请求异常：{error}"
            return None

    def read_shoutbox(self):
        return self.get("/api/shoutbox")

    def extract_feedback(self, raw_text, username, message):
        try:
            payload = json.loads(raw_text or "")
        except Exception:
            return Observation(False, False, reason="喊话区响应不是 JSON", retry_allowed=False)
        if not payload.get("ok"):
            return Observation(False, False,
                               reason=str(payload.get("error") or "喊话区读取失败"),
                               retry_allowed=False)
        messages = ((payload.get("data") or {}).get("messages") or [])
        if not isinstance(messages, list):
            return Observation(False, False, reason="喊话区消息格式异常", retry_allowed=False)

        now = time.time()
        rows = []
        for idx, item in enumerate(messages):
            if not isinstance(item, dict):
                continue
            sender = str(item.get("username") or "")
            text = str(item.get("text") or "")
            created_at = item.get("created_at")
            age = int(max(0, now - float(created_at))) if isinstance(created_at, (int, float)) else None
            rows.append(ChatRow(idx, f"{sender} {text}".strip(), age, "row"))

        terms = ("阁主", message.split("，")[-1])
        target = next((row for row in reversed(rows)
                       if username in row.text and all(term in row.text for term in terms)), None)
        if not target:
            return Observation(True, False, reason="喊话区未出现当前用户消息")

        reward_term = "上传量" if "上传" in message else "魔力值" if "魔力" in message else ""
        candidates = sorted((row for row in rows if row.index != target.index),
                            key=lambda row: abs(row.index - target.index))
        for row in candidates[:20]:
            text = row.text
            if "系统:" not in text or f"@{username}" not in text:
                continue
            if "已经求过奖励" in text or "明天再来" in text or not reward_term or reward_term in text:
                return Observation(True, True, feedback=row)
        return Observation(True, True, reason="未解析到反馈")
