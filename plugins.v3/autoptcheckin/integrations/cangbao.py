"""藏宝阁（cangbao）官方 API Token 双通道；配置 cangbao_apikey 时启用。

契约（实测确认）：
- 鉴权：`Authorization: Bearer <token>`（也兼容 `X-API-Key`）；Token 不进 URL / 日志 / 通知；
- 状态回读：`GET api/v1/profile`，响应 `{ok: true, data: {checked_in_today, checkin_streak, ...}}`；
- 签到提交：`POST api/checkin`（JSON `{}`，无需 CSRF），提交回执仅补充 `+bonus 魔力` 文案；
- 提交后无条件回读 `GET api/v1/profile` 确认 `checked_in_today is True` 才判 `SUCCESS`，绝不重放。
未配置 `cangbao_apikey` 时执行边界回退 Cookie 通道（`sites/native/cangbao.py`）。
"""
import json

from ..core.models import LoginResult, LoginStatus, SignResult, SignStatus

PROFILE_PATH = "api/v1/profile"
CHECKIN_PATH = "api/checkin"


def _default_request(method, url, *, headers, payload, proxy=False):
    from app.sdk.network import RequestUtils

    kwargs = {"timeout": 20, "headers": headers, "content_type": "application/json"}
    if proxy:
        try:
            from app.core.config import settings
            if settings.PROXY:
                kwargs["proxies"] = settings.PROXY
        except Exception:
            pass
    util = RequestUtils(**kwargs)
    if method == "GET":
        return util.get_res(url=url, raise_exception=True)
    return util.post_res(url=url, json=payload, raise_exception=True)


def _api_key(info, config):
    return str((config or {}).get("cangbao_apikey") or (info or {}).get("cangbao_apikey") or "").strip()


def _envelope(response):
    if response is None:
        return None
    try:
        data = json.loads(response.text)
    except (TypeError, ValueError, AttributeError):
        return None
    return data if isinstance(data, dict) else None


def _profile_data(envelope):
    if not isinstance(envelope, dict):
        return {}
    data = envelope.get("data")
    return data if isinstance(data, dict) else {}


def _streak_suffix(data):
    streak = data.get("checkin_streak")
    if type(streak) is int and streak > 0:
        return f"（连签 {streak} 天）"
    return ""


def _read_profile(site, request, headers, proxy):
    try:
        resp = request("GET", site.url + PROFILE_PATH, headers=headers, payload=None, proxy=proxy)
    except Exception as exc:
        return None, None, exc
    return resp, _envelope(resp), None


def run_cangbao_api(site, info, *, config=None, cancel=None, read_only=False, request=None):
    """API Token 通道签到；read_only 只做 profile 回读，绝不提交签到。"""
    apikey = _api_key(info, config)
    if not apikey:
        return SignResult(SignStatus.SKIPPED, "未配置 cangbao_apikey，不走 API 通道")
    if cancel is not None and cancel.is_set():
        return SignResult(SignStatus.CANCELLED, "已停止，未访问")
    request = request or _default_request
    proxy = bool((info or {}).get("proxy"))
    headers = {"Authorization": f"Bearer {apikey}", "Accept": "application/json"}

    pre_resp, pre_env, pre_exc = _read_profile(site, request, headers, proxy)
    if pre_exc is not None:
        return SignResult(SignStatus.NETWORK_ERROR, f"藏宝阁 API 不可达：{type(pre_exc).__name__}")
    pre_code = getattr(pre_resp, "status_code", None)
    if pre_code in (401, 403):
        return SignResult(SignStatus.AUTH_FAILED, f"藏宝阁 API Token 无效或已失效（HTTP {pre_code}）")
    if pre_code == 429:
        return SignResult(SignStatus.PROTOCOL_PENDING, "藏宝阁 API 限流（HTTP 429），待下轮重试")
    if pre_code != 200 or pre_env is None:
        return SignResult(SignStatus.NETWORK_ERROR, f"藏宝阁 API 状态不可读（HTTP {pre_code}）")
    if pre_env.get("ok") is not True:
        return SignResult(SignStatus.UNCONFIRMED, "藏宝阁 API 状态未确认：ok=false")
    pre_data = _profile_data(pre_env)
    if pre_data.get("checked_in_today") is True:
        return SignResult(SignStatus.ALREADY, f"今日已签到（API）{_streak_suffix(pre_data)}")
    if read_only:
        if pre_data.get("checked_in_today") is False:
            return SignResult(SignStatus.UNCONFIRMED, "今日尚未签到（API 只读核验）")
        return SignResult(SignStatus.UNCONFIRMED, "藏宝阁 API 状态未确认：缺少 checked_in_today")

    if cancel is not None and cancel.is_set():
        return SignResult(SignStatus.CANCELLED, "已停止，未提交签到")

    receipt = None
    submit_error = ""
    try:
        resp = request("POST", site.url + CHECKIN_PATH, headers=headers, payload={}, proxy=proxy)
        code = getattr(resp, "status_code", None)
        receipt = _envelope(resp)
        if code in (401, 403):
            submit_error = f"签到提交未授权（HTTP {code}）"
        elif code != 200:
            submit_error = f"签到提交未受理：HTTP {code}"
        elif receipt is None:
            submit_error = "签到提交响应不是有效 JSON"
        elif receipt.get("ok") is not True:
            submit_error = "签到提交被拒：接口返回 ok=false"
    except Exception as exc:
        submit_error = f"签到提交异常：{type(exc).__name__}（结果未知）"
    finally:
        after_resp, after_env, after_exc = _read_profile(site, request, headers, proxy)

    if after_exc is not None or after_resp is None:
        return SignResult(SignStatus.UNCONFIRMED,
                          (submit_error + "；" if submit_error else "")
                          + "尝试签到后回读未确认（API 不可达）")
    after_code = getattr(after_resp, "status_code", None)
    if after_code in (401, 403):
        return SignResult(SignStatus.AUTH_FAILED, f"藏宝阁 API Token 无效或已失效（HTTP {after_code}）")
    if after_code != 200 or after_env is None:
        return SignResult(SignStatus.UNCONFIRMED,
                          (submit_error + "；" if submit_error else "")
                          + f"尝试签到后回读未确认（HTTP {after_code}）")
    after_data = _profile_data(after_env)
    if after_env.get("ok") is True and after_data.get("checked_in_today") is True:
        parts = []
        receipt_data = _profile_data(receipt) if isinstance(receipt, dict) and not submit_error else {}
        bonus = receipt_data.get("bonus")
        if type(bonus) in (int, float):
            parts.append(f"+{bonus} 魔力")
        streak = after_data.get("checkin_streak")
        if type(streak) is int and streak > 0:
            parts.append(f"连签 {streak} 天")
        return SignResult(SignStatus.SUCCESS,
                          "签到成功（API）" + ("（" + "，".join(parts) + "）" if parts else ""))
    return SignResult(SignStatus.UNCONFIRMED, submit_error or "已尝试签到，但回读仍为未签到")


def verify_cangbao_login(site, info, *, config=None, request=None):
    """API Token 探活：调用 GET api/v1/profile 校验 Token 有效性。"""
    apikey = _api_key(info, config)
    if not apikey:
        return LoginResult(LoginStatus.UNCONFIRMED, "未配置 cangbao_apikey，登录轨走 Cookie（防御位）",
                           site_id=site.id)
    request = request or _default_request
    proxy = bool((info or {}).get("proxy"))
    headers = {"Authorization": f"Bearer {apikey}", "Accept": "application/json"}
    resp, env, exc = _read_profile(site, request, headers, proxy)
    if exc is not None:
        return LoginResult(LoginStatus.UNCONFIRMED, f"藏宝阁 API 不可达：{type(exc).__name__}",
                           site_id=site.id)
    code = getattr(resp, "status_code", None)
    if code in (401, 403):
        return LoginResult(LoginStatus.AUTH_FAILED, f"藏宝阁 API Token 无效或已失效（HTTP {code}）",
                           site_id=site.id)
    if code != 200 or env is None or env.get("ok") is not True:
        return LoginResult(LoginStatus.UNCONFIRMED, f"藏宝阁 API 探活未确认（HTTP {code}）",
                           site_id=site.id)
    data = _profile_data(env)
    return LoginResult(LoginStatus.LOGIN_OK, f"已登录（API）{_streak_suffix(data)}", site_id=site.id)
