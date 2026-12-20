"""StageAbove（原 PTSKit）REST API 签到与登录探活。

架构（2026-12 实测）：
- 站点已由 NexusPHP 迁移至 Go + Vue SPA（https://www.stageabove.top/）。
- /api/* 使用 `Authorization: Bearer <token>` 鉴权，不识别 `X-API-Key`：
  - 优先通道：长期 API Token（ptskit_apikey，形如 sta_...）；
  - 回退通道：站点 Cookie 调 `GET /session/token` 换取 60 分钟 JWT。
- `POST /api/checkin` 强制校验设备 Cookie `stageabove_device`（Max-Age=1 年）：
  缺失返回 HTTP 403「设备凭证缺失，请退出后重新登录再做签到」。
  因此「ptskit_apikey + 仅 stageabove_device」即可长期免维护签到，无需短命 stageabove_token。
"""
import base64
import hashlib
import json
from urllib.parse import urljoin

from ..core.models import LoginResult, LoginStatus, RewardSummary, SignResult, SignStatus

DEFAULT_BASE_URL = "https://www.stageabove.top/"
TOKEN_PATH = "/session/token"
ME_PATH = "/api/auth/me"
CHECKIN_PATH = "/api/checkin"
POW_PATH = "/api/checkin/pow"
CAPTCHA_PATH = "/api/auth/captcha"
DEVICE_COOKIE_NAME = "stageabove_device"
POW_MAX_ATTEMPTS = 20_000_000


def _api_key(info, config):
    return str((config or {}).get("ptskit_apikey") or (info or {}).get("ptskit_apikey") or "").strip()


def _base_url(site, info):
    raw = str((info or {}).get("url") or getattr(site, "url", "") or DEFAULT_BASE_URL).strip()
    if not raw:
        raw = DEFAULT_BASE_URL
    # 过渡期 MP 站点可能仍保留旧域名 ptskit.org，统一打到新站 StageAbove API。
    if "ptskit.org" in raw.lower():
        return DEFAULT_BASE_URL
    return raw.rstrip("/") + "/"


def extract_device_cookie(raw_cookie: str) -> str:
    """从 Cookie 字符串中提取 stageabove_device=<val>，忽略短命 stageabove_token。"""
    if not raw_cookie:
        return ""
    for part in str(raw_cookie).split(";"):
        if "=" not in part:
            continue
        name, value = part.split("=", 1)
        if name.strip() == DEVICE_COOKIE_NAME:
            cleaned = value.strip().strip('"')
            if cleaned:
                return f"{DEVICE_COOKIE_NAME}={cleaned}"
    return ""


def resolve_device_cookie(site_id, info, *, get_data=None, custom_cookie="", url=DEFAULT_BASE_URL) -> str:
    """按 cookies.table → MP 站点 Cookie → custom_cookie → CookieCloud 顺序提取设备 Cookie。"""
    candidates = []
    if callable(get_data):
        try:
            table = get_data("cookies.table")
            entry = table.get(str(site_id)) if isinstance(table, dict) else None
            if isinstance(entry, dict) and entry.get("cookie"):
                candidates.append(str(entry["cookie"]))
        except Exception:
            pass
    if (info or {}).get("cookie"):
        candidates.append(str(info["cookie"]))
    if custom_cookie:
        candidates.append(str(custom_cookie))
    for raw in candidates:
        found = extract_device_cookie(raw)
        if found:
            return found
    try:
        from ..core.credentials import cookiecloud_candidate
        # 优先按新站域名（url=base_url）查 CookieCloud，避免 MP 站点仍挂旧 ptskit.org 时漏取 stageabove_device。
        lookup_urls = [url]
        info_url = str((info or {}).get("url") or "").strip()
        if info_url and info_url != url and "ptskit.org" not in info_url.lower():
            lookup_urls.append(info_url)
        for lookup in lookup_urls:
            cloud = cookiecloud_candidate(lookup)
            if cloud.credential is not None and cloud.credential.value:
                found = extract_device_cookie(cloud.credential.value)
                if found:
                    return found
    except Exception:
        pass
    return ""


def solve_pow(challenge: str, difficulty: int, *, cancel=None, max_attempts: int = POW_MAX_ATTEMPTS) -> str | None:
    """求解 StageAbove SHA-256 工作量证明（与站点 pow-worker.js 算法完全一致）。"""
    if not challenge:
        return None
    diff = max(1, min(6, int(difficulty or 4)))
    full_bytes = diff // 2
    odd = diff % 2 == 1
    prefix = hashlib.sha256(str(challenge).encode("utf-8"))
    for nonce in range(max_attempts):
        if cancel is not None and (nonce & 0x3FFF) == 0 and cancel.is_set():
            return None
        hasher = prefix.copy()
        hasher.update(str(nonce).encode("ascii"))
        digest = hasher.digest()
        if any(digest[i] != 0 for i in range(full_bytes)):
            continue
        if odd and (digest[full_bytes] >> 4) != 0:
            continue
        return str(nonce)
    return None


def _envelope(response):
    if response is None:
        return None
    try:
        data = json.loads(response.text)
    except (TypeError, ValueError, AttributeError):
        return None
    return data if isinstance(data, dict) else None


def _message(envelope) -> str:
    value = envelope.get("message") if isinstance(envelope, dict) else None
    return value.strip() if isinstance(value, str) else ""


def _default_request(method, url, *, headers, payload, proxy=False):
    from app.sdk.config import settings
    from app.sdk.network import RequestUtils

    proxies = settings.PROXY if proxy else None
    util = RequestUtils(timeout=20, headers=headers, proxies=proxies,
                        content_type="application/json")
    if method == "GET":
        return util.get_res(url=url, raise_exception=True)
    return util.post_res(url=url, json=payload, raise_exception=True)


def _decode_captcha_bytes(data_uri: str) -> bytes:
    if not isinstance(data_uri, str) or not data_uri:
        return b""
    raw = data_uri.split(",", 1)[1] if "," in data_uri else data_uri
    try:
        return base64.b64decode(raw)
    except Exception:
        return b""


def _solve_captcha_payload(base_url, headers, request, *, ocr=None):
    try:
        response = request("GET", urljoin(base_url, CAPTCHA_PATH), headers=headers, payload=None)
    except Exception as exc:
        return None, f"获取图形验证码失败：{type(exc).__name__}"
    envelope = _envelope(response)
    data = envelope.get("data") if isinstance(envelope, dict) else None
    if not isinstance(data, dict) or not data.get("captcha_id") or not data.get("image"):
        return None, "图形验证码响应无效"
    image_bytes = _decode_captcha_bytes(data["image"])
    if not image_bytes:
        return None, "图形验证码图片解码失败"
    solver = ocr
    if solver is None:
        try:
            from ..helper.ocr_helper import recognize_captcha
            solver = recognize_captcha
        except Exception:
            solver = None
    if solver is None:
        return None, "StageAbove 开启了图形验证码，但 OCR 不可用"
    answer = None
    for engine in ("ddddocr", "ocrhelper"):
        try:
            candidate = solver(image_bytes=image_bytes, min_len=4, max_len=6, engine=engine)
        except Exception:
            candidate = None
        if candidate and str(candidate).strip():
            answer = str(candidate).strip()
            break
    if not answer:
        return None, "StageAbove 图形验证码识别失败"
    return {"captcha_id": data["captcha_id"], "captcha_answer": answer}, ""


def _status_reward(payload_data) -> RewardSummary | None:
    if not isinstance(payload_data, dict):
        return None
    reward = payload_data.get("reward")
    if isinstance(reward, (int, float)) and not isinstance(reward, bool):
        shown = str(int(reward)) if float(reward).is_integer() else str(reward)
        return RewardSummary(reported=shown)
    return None


def _execute_checkin(base_url, bearer_token, request, *, device_cookie="", cancel=None,
                     read_only=False, ocr=None, transport_label="API",
                     has_device_hint=True):
    """共享签到主流程：支持 Bearer API Token 与 Cookie 换取的临时 JWT 两种调用方。"""
    headers = {
        "Authorization": f"Bearer {bearer_token}",
        "Accept": "application/json",
    }
    if device_cookie:
        headers["Cookie"] = device_cookie

    def _check_cancel():
        return SignResult(SignStatus.CANCELLED, "已停止，未访问") if (cancel is not None and cancel.is_set()) else None

    def _read_status():
        try:
            response = request("GET", urljoin(base_url, CHECKIN_PATH), headers=headers, payload=None)
        except Exception as exc:
            return None, SignResult(SignStatus.NETWORK_ERROR, f"StageAbove 签到状态不可达：{type(exc).__name__}")
        code = getattr(response, "status_code", None)
        envelope = _envelope(response)
        if code == 401:
            msg = "StageAbove API Token 无效或已失效（HTTP 401）" if transport_label == "API" else "StageAbove Cookie 已失效（HTTP 401）"
            return None, SignResult(SignStatus.AUTH_FAILED, msg)
        if code == 403:
            return None, SignResult(SignStatus.AUTH_FAILED,
                                    f"StageAbove 访问被拒（HTTP 403）：{_message(envelope)[:60] or '无权限'}")
        if code == 429:
            return None, SignResult(SignStatus.PROTOCOL_PENDING, "StageAbove 接口限流（HTTP 429），待下轮重试")
        if code is None or code >= 500 or code == 0:
            return None, SignResult(SignStatus.NETWORK_ERROR, f"StageAbove 接口异常（HTTP {code or 0}）")
        if envelope is None or envelope.get("code") != 0 or not isinstance(envelope.get("data"), dict):
            return None, SignResult(SignStatus.UNCONFIRMED,
                                    f"StageAbove 签到状态不可读（HTTP {code}）：{_message(envelope)[:60] or '非 JSON'}")
        return envelope["data"], None

    if (cancelled := _check_cancel()) is not None:
        return cancelled

    status_data, err = _read_status()
    if err is not None:
        return err
    if status_data.get("enabled") is False:
        return SignResult(SignStatus.MAINTENANCE, "StageAbove 签到功能已关闭")
    if status_data.get("checked_today") is True:
        return SignResult(SignStatus.ALREADY, f"今日已签到（{transport_label}）")
    if read_only:
        return SignResult(SignStatus.UNCONFIRMED,
                          f"StageAbove {transport_label} 有效，今日尚未签到（只读核验未提交）")

    if has_device_hint and not device_cookie:
        return SignResult(SignStatus.AUTH_FAILED,
                          "缺少 stageabove_device 设备凭证，请在站点管理 Cookie 中补充 stageabove_device")

    captcha_enabled = bool(status_data.get("captcha_enabled"))
    pow_enabled = bool(status_data.get("pow_enabled"))

    for attempt in range(2):
        if (cancelled := _check_cancel()) is not None:
            return cancelled
        payload = {}
        if captcha_enabled:
            payload, cap_err = _solve_captcha_payload(base_url, headers, request, ocr=ocr)
            if payload is None:
                return SignResult(SignStatus.UNCONFIRMED, cap_err)
        elif pow_enabled:
            try:
                pow_resp = request("GET", urljoin(base_url, POW_PATH), headers=headers, payload=None)
            except Exception as exc:
                return SignResult(SignStatus.NETWORK_ERROR, f"StageAbove PoW 获取失败：{type(exc).__name__}")
            pow_code = getattr(pow_resp, "status_code", None)
            pow_env = _envelope(pow_resp)
            if pow_code == 401:
                return SignResult(SignStatus.AUTH_FAILED, f"StageAbove {transport_label} 凭证已失效（HTTP 401）")
            pow_data = pow_env.get("data") if isinstance(pow_env, dict) and pow_env.get("code") == 0 else None
            if not isinstance(pow_data, dict) or not pow_data.get("pow_id") or not pow_data.get("challenge"):
                return SignResult(SignStatus.UNCONFIRMED,
                                  f"StageAbove PoW 响应无效（HTTP {pow_code}）")
            nonce = solve_pow(pow_data["challenge"], pow_data.get("difficulty", 4), cancel=cancel)
            if nonce is None:
                if cancel is not None and cancel.is_set():
                    return SignResult(SignStatus.CANCELLED, "已停止，未提交")
                return SignResult(SignStatus.UNCONFIRMED, "StageAbove PoW 求解失败")
            payload = {"pow_id": pow_data["pow_id"], "pow_nonce": nonce}

        try:
            post_resp = request("POST", urljoin(base_url, CHECKIN_PATH), headers=headers, payload=payload)
        except Exception as exc:
            return SignResult(SignStatus.NETWORK_ERROR, f"StageAbove 签到提交不可达：{type(exc).__name__}")
        post_code = getattr(post_resp, "status_code", None)
        post_env = _envelope(post_resp)
        post_msg = _message(post_env)
        if post_code == 409:
            return SignResult(SignStatus.ALREADY, f"今日已签到（{transport_label}）")
        if post_code == 410 and attempt == 0:
            continue
        if post_code == 401:
            return SignResult(SignStatus.AUTH_FAILED, f"StageAbove {transport_label} 凭证无效或已失效（HTTP 401）")
        if post_code == 403:
            if "设备凭证" in post_msg:
                return SignResult(SignStatus.AUTH_FAILED,
                                  "StageAbove 缺少或失效设备凭证 stageabove_device（请在站点管理 Cookie 中补充）")
            return SignResult(SignStatus.AUTH_FAILED,
                              f"StageAbove 签到被拒（HTTP 403）：{post_msg[:60] or '无权限'}")
        if post_code == 429:
            return SignResult(SignStatus.PROTOCOL_PENDING, "StageAbove 签到限流（HTTP 429），待下轮重试")
        if post_code == 200 and isinstance(post_env, dict) and post_env.get("code") == 0:
            reward = _status_reward(post_env.get("data"))
            after_data, after_err = _read_status()
            if after_err is None and after_data.get("checked_today") is True:
                suffix = f"，奖励 {reward.reported}" if reward and reward.reported else ""
                return SignResult(SignStatus.SUCCESS, f"签到成功（{transport_label}{suffix}）", reward=reward)
            return SignResult(SignStatus.UNCONFIRMED, "已提交签到，但回读未确认今日已签状态")
        return SignResult(SignStatus.UNCONFIRMED,
                          f"StageAbove 签到未确认（HTTP {post_code}）：{post_msg[:80] or '无消息'}")

    return SignResult(SignStatus.UNCONFIRMED, "StageAbove 验证挑战已过期（HTTP 410），待下轮重试")


def _http_request_adapter(http):
    def request(method, url, *, headers, payload):
        if method == "GET":
            return http.get(url, headers=headers)
        return http.post(url, json=payload, headers=headers)
    return request


def _fetch_session_token(base_url, http):
    try:
        response = http.get(urljoin(base_url, TOKEN_PATH), headers={"Accept": "application/json"})
    except Exception as exc:
        return "", SignResult(SignStatus.NETWORK_ERROR, f"StageAbove 会话换取失败：{type(exc).__name__}")
    code = getattr(response, "status_code", None)
    envelope = _envelope(response)
    if code == 401:
        return "", SignResult(SignStatus.AUTH_FAILED, "StageAbove Cookie 已失效（可配置 ptskit_apikey 长期免登录）")
    if code is None or code >= 500 or code == 0:
        return "", SignResult(SignStatus.NETWORK_ERROR, f"StageAbove 会话接口异常（HTTP {code or 0}）")
    data = envelope.get("data") if isinstance(envelope, dict) and envelope.get("code") == 0 else None
    token = str((data or {}).get("token") or "").strip() if isinstance(data, dict) else ""
    if not token:
        return "", SignResult(SignStatus.UNCONFIRMED, f"StageAbove 未返回会话 Token（HTTP {code}）")
    return token, None


def run_ptskit_api(site, info, *, config=None, cancel=None, read_only=False,
                   request=None, get_data=None, custom_cookie="", proxy=None, ocr=None):
    """ptskit_apikey 优先通道：Bearer API Token + 长效 stageabove_device Cookie。"""
    apikey = _api_key(info, config)
    if not apikey:
        return SignResult(SignStatus.SKIPPED, "未配置 ptskit_apikey，不走 API 通道")
    base_url = _base_url(site, info)
    device_cookie = resolve_device_cookie(
        getattr(site, "id", "ptskit"), info,
        get_data=get_data, custom_cookie=custom_cookie, url=base_url,
    )
    # 遵循 siteconf.resolve 显式 false 终结继承约定：仅 proxy is None 时回退 info['proxy']。
    use_proxy = bool((info or {}).get("proxy")) if proxy is None else bool(proxy)
    req = request or (lambda method, url, *, headers, payload:
                      _default_request(method, url, headers=headers, payload=payload, proxy=use_proxy))
    return _execute_checkin(
        base_url, apikey, req,
        device_cookie=device_cookie,
        cancel=cancel,
        read_only=read_only,
        ocr=ocr,
        transport_label="API",
        has_device_hint=True,
    )


def run_ptskit_cookie(site, ctx, *, read_only=False):
    """Cookie 回退通道：GET /session/token 换临时 JWT，再走共享签到流程。"""
    base_url = _base_url(site, None)
    token, err = _fetch_session_token(base_url, ctx.http)
    if err is not None:
        return err
    return _execute_checkin(
        base_url, token, _http_request_adapter(ctx.http),
        device_cookie="",  # ctx.http 会话 jar 已携带站点 Cookie 并自动续期 Set-Cookie。
        cancel=ctx.cancel,
        read_only=read_only,
        ocr=getattr(ctx, "ocr", None),
        transport_label="Cookie",
        has_device_hint=False,
    )


def verify_ptskit_login(site, info, *, config=None, request=None,
                        get_data=None, custom_cookie="", proxy=None):
    """API Token 探活（登录轨分流）：GET /api/auth/me 验证 Token 与设备凭证状态。"""
    apikey = _api_key(info, config)
    if not apikey:
        return LoginResult(LoginStatus.UNCONFIRMED, "未配置 ptskit_apikey，登录轨走 Cookie（防御位）")
    base_url = _base_url(site, info)
    use_proxy = bool((info or {}).get("proxy")) if proxy is None else bool(proxy)
    req = request or (lambda method, url, *, headers, payload:
                      _default_request(method, url, headers=headers, payload=payload, proxy=use_proxy))
    headers = {"Authorization": f"Bearer {apikey}", "Accept": "application/json"}
    try:
        response = req("GET", urljoin(base_url, ME_PATH), headers=headers, payload=None)
    except Exception as exc:
        return LoginResult(LoginStatus.UNCONFIRMED, f"StageAbove API 不可达：{type(exc).__name__}")
    code = getattr(response, "status_code", None)
    envelope = _envelope(response)
    if code in (401, 403):
        return LoginResult(LoginStatus.AUTH_FAILED, f"StageAbove API Token 无效或被拒（HTTP {code}）")
    if code == 429:
        return LoginResult(LoginStatus.UNCONFIRMED, "StageAbove API 限流（HTTP 429），待下轮重试")
    if envelope is None or envelope.get("code") != 0 or not isinstance(envelope.get("data"), dict):
        return LoginResult(LoginStatus.UNCONFIRMED,
                           f"StageAbove API 探活不可读（HTTP {code}）：{_message(envelope)[:60] or '非 JSON'}")
    user = envelope["data"].get("user") if isinstance(envelope["data"].get("user"), dict) else {}
    username = str(user.get("username") or "").strip()
    who = f"：{username}" if username else ""
    device_cookie = resolve_device_cookie(
        getattr(site, "id", "ptskit"), info,
        get_data=get_data, custom_cookie=custom_cookie, url=base_url,
    )
    if device_cookie:
        return LoginResult(LoginStatus.LOGIN_OK, f"API 探活成功{who}（Token 与设备凭证就绪）")
    return LoginResult(LoginStatus.LOGIN_OK,
                       f"API 探活成功{who}（注意：缺少 stageabove_device，签到将被拒）")


def verify_ptskit_cookie_login(site, http):
    """Cookie 登录轨：GET /session/token 换临时 JWT 后请求 GET /api/auth/me。"""
    base_url = _base_url(site, None)
    token, err = _fetch_session_token(base_url, http)
    if err is not None:
        if err.status == SignStatus.AUTH_FAILED:
            return LoginResult(LoginStatus.AUTH_FAILED, err.message, site_id=getattr(site, "id", "ptskit"))
        return LoginResult(LoginStatus.UNCONFIRMED, err.message, site_id=getattr(site, "id", "ptskit"))
    try:
        response = http.get(urljoin(base_url, ME_PATH),
                            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"})
    except Exception as exc:
        return LoginResult(LoginStatus.UNCONFIRMED, f"StageAbove 登录核验不可达：{type(exc).__name__}",
                           site_id=getattr(site, "id", "ptskit"))
    code = getattr(response, "status_code", None)
    envelope = _envelope(response)
    if code in (401, 403):
        return LoginResult(LoginStatus.AUTH_FAILED, f"StageAbove Cookie 登录态无效（HTTP {code}）",
                           site_id=getattr(site, "id", "ptskit"))
    if envelope is None or envelope.get("code") != 0 or not isinstance(envelope.get("data"), dict):
        return LoginResult(LoginStatus.UNCONFIRMED, f"StageAbove 登录核验不可读（HTTP {code}）",
                           site_id=getattr(site, "id", "ptskit"))
    user = envelope["data"].get("user") if isinstance(envelope["data"].get("user"), dict) else {}
    username = str(user.get("username") or "").strip()
    who = f"：{username}" if username else ""
    return LoginResult(LoginStatus.LOGIN_OK, f"已登录{who}（Cookie 会话已续期）",
                       site_id=getattr(site, "id", "ptskit"))
