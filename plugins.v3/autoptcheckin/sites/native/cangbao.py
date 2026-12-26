"""藏宝阁（cangbao）新版 JSON API：/api/me 回读 + POST /api/checkin 提交 + 提交后再回读。

2026-12 站点从 NexusPHP 重构为前后端分离应用：首页 `/` 对未登录请求也返回 HTTP 200 载入页，
旧 `/attendance.php` 表单已失效。因此：
- 签到前读与提交后回读统一走 `GET /api/me`（`ok: true` + `data.user.checked_in_today`）；
- 签到提交走 `POST /api/checkin`（JSON `{}`，无需 CSRF），提交回执仅作奖励消息补充，不单独定成功；
- 登录轨由 `verify_login` 调 `GET /api/me` 判定（HTTP 401 -> AUTH_FAILED），避免首页 200 误判。
"""
import json

from ...core.models import LoginResult, LoginStatus, SignStatus
from ...core.sitemodel import RecordSpec, SiteModule

_ME_PATH = "api/me"
_CHECKIN_PATH = "api/checkin"


def _payload(page):
    """Envelope dict or None (non-200/empty/malformed is never guessed)."""
    if page is None or page.status_code != 200 or not (page.text or "").strip():
        return None
    try:
        payload = json.loads(page.text)
    except ValueError:
        return None
    return payload if isinstance(payload, dict) else None


def _data(payload):
    return payload.get("data") if isinstance(payload.get("data"), dict) else {}


def _user(payload):
    data = _data(payload)
    return data.get("user") if isinstance(data.get("user"), dict) else {}


def _is_ok(payload):
    return isinstance(payload, dict) and payload.get("ok") is True


def _streak_suffix(data):
    streak = data.get("checkin_streak")
    if type(streak) is int and streak > 0:
        return f"（连签 {streak} 天）"
    return ""


class Cangbao(SiteModule):
    id = "cangbao"
    name = "藏宝阁"
    url = "https://cangbao.ge/"
    record_spec = RecordSpec("", {})  # 结论在 signin/verify_login 内产出；此字段仅满足声明契约。

    def _read_me(self, http):
        """Return (page, payload, user); exceptions return (None, None, {})."""
        try:
            page = http.get(self.url + _ME_PATH)
        except Exception:
            return None, None, {}
        payload = _payload(page)
        if payload is None:
            return page, None, {}
        return page, payload, _user(payload)

    def read_status(self, ctx):
        """只读回读签到状态，不发起任何写操作。"""
        if ctx.cancel.is_set():
            return ctx.result(status=SignStatus.CANCELLED)
        try:
            pre_page = ctx.http.get(self.url + _ME_PATH)
        except Exception as exc:
            return ctx.result(status=SignStatus.NETWORK_ERROR,
                              message=f"签到状态不可达：{type(exc).__name__}")
        if pre_page is not None and pre_page.status_code == 401:
            return ctx.result(status=SignStatus.AUTH_FAILED, message="回读未登录（HTTP 401）")
        pre = _payload(pre_page)
        if pre is None:
            status = pre_page.status_code if pre_page is not None else 0
            return ctx.result(status=SignStatus.NETWORK_ERROR,
                              message=f"签到状态不可读：HTTP {status} 或非 JSON 响应")
        if not _is_ok(pre):
            return ctx.result(status=SignStatus.UNCONFIRMED,
                              message="签到状态未确认：接口返回 ok=false")
        pre_user = _user(pre)
        if pre_user.get("checked_in_today") is True:
            return ctx.result(status=SignStatus.ALREADY,
                              message=f"今日已签到{_streak_suffix(pre_user)}")
        if pre_user.get("checked_in_today") is False:
            return ctx.result(status=SignStatus.UNCONFIRMED, message="今日尚未签到")
        return ctx.result(status=SignStatus.UNCONFIRMED,
                          message="签到状态未确认：缺少 checked_in_today 字段")

    def verify_login(self, http):
        """通过 GET /api/me 校验 Cookie 登录态（避免 SPA 首页 200 误判）。"""
        try:
            page = http.get(self.url + _ME_PATH)
        except Exception as exc:
            return LoginResult(LoginStatus.UNCONFIRMED,
                               f"登录校验不可达：{type(exc).__name__}", site_id=self.id)
        if page is not None and page.status_code == 401:
            return LoginResult(LoginStatus.AUTH_FAILED,
                               "Cookie 已失效（HTTP 401 未登录）", site_id=self.id)
        payload = _payload(page)
        if payload is None:
            code = page.status_code if page is not None else 0
            detail = f"HTTP {code}" if code else "网络无响应"
            return LoginResult(LoginStatus.UNCONFIRMED,
                               f"登录校验响应异常：{detail}", site_id=self.id)
        user = _user(payload)
        if not _is_ok(payload) or not user:
            return LoginResult(LoginStatus.UNCONFIRMED,
                               "登录状态未确认：接口未返回有效用户数据", site_id=self.id)
        return LoginResult(LoginStatus.LOGIN_OK,
                           f"已登录{_streak_suffix(user)}", site_id=self.id)

    def signin(self, ctx):
        if ctx.cancel.is_set():
            return ctx.result(status=SignStatus.CANCELLED)
        try:
            pre_page = ctx.http.get(self.url + _ME_PATH)
        except Exception as exc:
            return ctx.result(status=SignStatus.NETWORK_ERROR,
                              message=f"签到状态不可达：{type(exc).__name__}")
        if pre_page is not None and pre_page.status_code == 401:
            return ctx.result(status=SignStatus.AUTH_FAILED, message="回读未登录（HTTP 401）")
        pre = _payload(pre_page)
        if pre is None:
            status = pre_page.status_code if pre_page is not None else 0
            return ctx.result(status=SignStatus.NETWORK_ERROR,
                              message=f"签到状态不可读：HTTP {status} 或非 JSON 响应")
        if not _is_ok(pre):
            return ctx.result(status=SignStatus.UNCONFIRMED,
                              message="签到状态未确认：接口返回 ok=false")
        pre_user = _user(pre)
        if pre_user.get("checked_in_today") is True:
            return ctx.result(status=SignStatus.ALREADY,
                              message=f"今日已签到{_streak_suffix(pre_user)}")

        if ctx.cancel.is_set():
            return ctx.result(status=SignStatus.CANCELLED)
        receipt = None
        submit_error = ""
        try:
            response = ctx.http.post(
                self.url + _CHECKIN_PATH, json={},
                referer=self.url, allow_redirects=False)
            status = response.status_code if response is not None else 0
            receipt = _payload(response)
            if status == 401:
                submit_error = "签到提交未登录（HTTP 401）"
            elif status != 200:
                submit_error = f"签到提交未受理：HTTP {status}"
            elif receipt is None:
                submit_error = "签到提交响应不是有效 JSON"
            elif not _is_ok(receipt):
                submit_error = "签到提交被拒：接口返回 ok=false"
        except Exception as exc:
            submit_error = f"签到提交异常：{type(exc).__name__}（结果未知）"
        finally:
            after_page, after_payload, after_data = self._read_me(ctx.http)

        if after_page is not None and after_page.status_code == 401:
            return ctx.result(status=SignStatus.AUTH_FAILED, message="回读未登录（HTTP 401）")
        if after_payload is None:
            return ctx.result(status=SignStatus.UNCONFIRMED,
                              message=(submit_error + "；" if submit_error else "")
                                      + "尝试签到后回读未确认（状态接口不可读）")
        if _is_ok(after_payload) and after_data.get("checked_in_today") is True:
            parts = []
            receipt_data = _data(receipt) if isinstance(receipt, dict) and not submit_error else {}
            bonus = receipt_data.get("bonus")
            if type(bonus) in (int, float):
                parts.append(f"+{bonus} 魔力")
            streak = after_data.get("checkin_streak")
            if type(streak) is int and streak > 0:
                parts.append(f"连签 {streak} 天")
            return ctx.result(status=SignStatus.SUCCESS,
                              message="签到成功" + ("（" + "，".join(parts) + "）" if parts else ""))
        return ctx.result(status=SignStatus.UNCONFIRMED,
                          message=submit_error or "已尝试签到，但回读仍为未签到")
