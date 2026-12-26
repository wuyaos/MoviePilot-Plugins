"""Native execution boundary: credentials and resources stay outside site declarations."""
import re
from urllib.parse import urljoin, urlsplit
from email.message import Message
from http.cookies import SimpleCookie
from uuid import uuid4
from threading import RLock
from http.cookiejar import CookieJar
from requests.cookies import create_cookie

from .cloak import native_cloak_client, CloakHttpClient, run_isolated
from . import cloudsign
from .siteconf import resolve as resolve_site_flags
from .credentials import Credential, cookiecloud_candidate
from .models import LoginPage, LoginResult, LoginStatus, SignResult, SignStatus
from .sitemodel import SignContext, page_available, page_maintenance


# Different site locks can write the same persisted table concurrently.
_COOKIE_TABLE_LOCK = RLock()


def decode_response(response):
    """Ignore requests' implicit latin-1 default when HTTP declares no charset."""
    content = response.content
    header = Message()
    header['content-type'] = response.headers.get('Content-Type', '')
    charset = header.get_content_charset()
    if charset:
        # 部分站点（如 TTG）误标 ISO-8859-1/ascii，页面实际是 UTF-8：latin-1 家族先按严格 UTF-8 试。
        if charset.lower() in ("latin-1", "iso-8859-1", "ascii", "us-ascii"):
            try:
                return content.decode("utf-8-sig")
            except UnicodeDecodeError:
                pass
        try:
            return content.decode(charset, errors='replace')
        except LookupError:
            pass
    try:
        return content.decode('utf-8-sig')
    except UnicodeDecodeError:
        # GBK is considered only after strict UTF-8 fails, never via a guess
        # that can reinterpret valid UTF-8 Chinese as another encoding.
        try:
            text = content.decode('gbk')
            if any('\u4e00' <= char <= '\u9fff' for char in text):
                return text
        except UnicodeDecodeError:
            pass
        return content.decode('utf-8', errors='replace')


_BROWSER_UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
               '(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36')


def browser_ua(value=None):
    """验证码图下载与会话校验都要求浏览器指纹：UA 为空/插件 UA/库默认 UA 时回退到固定浏览器 UA。"""
    text = str(value or '').strip()
    if text.startswith('Mozilla/5.0') and 'Plugin/' not in text:
        return text
    return _BROWSER_UA


_CAPTCHA_NOTE_KEYS = ('验证码', '驗證碼', '错误', '錯誤', '失败', '失敗', '成功',
                      '已經簽到', '已经签到', '簽到', '签到')


def response_note(page):
    """POST 响应诊断切片：状态码、是否仍是验证码表单、首个关键文案片段（history 是唯一现场）。"""
    if page is None:
        return {'status': None, 'still_captcha': False, 'snippet': ''}
    text = getattr(page, 'text', '') or ''
    if not isinstance(text, str):
        # 宿主解码层/测试替身可能给出非文本体：只留状态码，不猜内容。
        return {'status': getattr(page, 'status_code', None), 'still_captcha': False, 'snippet': ''}
    plain = re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', text)).strip()
    note = {'status': getattr(page, 'status_code', None),
            'still_captcha': 'imagestring' in text and 'imagehash' in text}
    for key in _CAPTCHA_NOTE_KEYS:
        index = plain.find(key)
        if index >= 0:
            note['snippet'] = plain[max(0, index - 40):index + 90]
            break
    else:
        note['snippet'] = plain[:120]
    return note


class NativeHttpClient:
    def __init__(self, credential, site_info, session=None):
        self.session = session
        self._owned_session = None
        self.credential = credential
        self.info = site_info
        self.last_post = None
        parsed = SimpleCookie()
        parsed.load(credential.value)
        self.cookies = {key: morsel.value for key, morsel in parsed.items()}
        self._cookie_jar = None
        self._cookie_snapshot = {}

    def _prepare_cookies(self, session, url):
        # Seed once with host scope; per-request dict cookies create unscoped duplicates
        # and resurrect values that the server deleted from its real cookie jar.
        cookies = session.cookies
        jar = cookies.jar if isinstance(getattr(cookies, 'jar', None), CookieJar) else cookies
        # 首次请求即锚定实际目标站点的 host：避免 MP 登记旧域/异 www. 域时 Cookie 种错域导致 0 Cookie，
        # 同时锁死首锚后不再向跨站重定向目标种植 Cookie（保持同源防泄漏边界）。
        self._cookie_url = getattr(self, '_cookie_url', None) or url or self.info.get('url')
        host = urlsplit(self._cookie_url).hostname
        previous = self._cookie_snapshot if self._cookie_jar is jar else {}
        for name in previous.keys() - self.cookies.keys():
            for cookie in list(jar):
                if cookie.name == name and cookie.domain.lstrip('.') == host and cookie.path == '/':
                    jar.clear(cookie.domain, cookie.path, cookie.name)
        for name, value in self.cookies.items():
            if previous.get(name) != value:
                cookie = create_cookie(name, value, domain=host, path='/')
                cookie.domain_specified = False
                jar.set_cookie(cookie)
        self._cookie_jar = jar
        self._cookie_snapshot = dict(self.cookies)

    def _refresh_cookies(self):
        # The persisted string has no domain/path fields: expose only this site's
        # root cookies. Private-path/foreign cookies stay scoped in the live jar.
        host = urlsplit(self._cookie_url).hostname
        secure = urlsplit(self._cookie_url).scheme == 'https'
        values = {}
        for cookie in sorted(self._cookie_jar, key=lambda item: len(item.domain)):
            domain = cookie.domain.lstrip('.')
            matches = host == domain or (cookie.domain_specified and host.endswith('.' + domain))
            if matches and cookie.path == '/' and not cookie.is_expired() and (secure or not cookie.secure):
                values[cookie.name] = cookie.value
        self.cookies = values
        self._cookie_snapshot = dict(values)

    def retain_cookies(self, names):
        self.cookies = {key: value for key, value in self.cookies.items() if key in names}
        for session in (self.session, self._owned_session):
            if session is not None:
                cookies = session.cookies
                jar = cookies.jar if isinstance(getattr(cookies, 'jar', None), CookieJar) else cookies
                for cookie in list(jar):
                    if cookie.name not in names:
                        jar.clear(cookie.domain, cookie.path, cookie.name)

    def _fetch(self, method, url, **kwargs):
        """页面、表单与验证码共用 Cookie/指纹；请求异常不换通道重放。"""
        from app.sdk.config import settings
        from app.sdk.network import RequestUtils
        referer = kwargs.pop('referer', self.info.get('url'))
        headers = dict(kwargs.pop('headers', None) or {})
        use_cffi = getattr(self.credential, 'impersonate', None) or self.info.get('impersonate')
        if use_cffi:
            from curl_cffi import requests as cffi_requests
            if self._owned_session is None:
                self._owned_session = cffi_requests.Session(impersonate='chrome')
            proxy = settings.PROXY if self.info.get('proxy') else None
            if isinstance(proxy, str):
                proxy = {'http': proxy, 'https': proxy}
            request_headers = {'User-Agent': browser_ua(self.info.get('ua'))}
            if referer:
                request_headers['Referer'] = referer
            request_headers.update(headers)
            self._prepare_cookies(self._owned_session, url)
            response = getattr(self._owned_session, method)(
                url, headers=request_headers, timeout=20,
                allow_redirects=kwargs.pop('allow_redirects', True),
                proxies=proxy,
                **kwargs)
            session = self._owned_session
        else:
            if self.session is None:
                if self._owned_session is None:
                    import requests
                    self._owned_session = requests.Session()
                session = self._owned_session
            else:
                session = self.session
            self._prepare_cookies(session, url)
            request = RequestUtils(session=session, cookies=None,
                                   ua=browser_ua(self.info.get('ua')), referer=referer,
                                   timeout=20, headers=headers or None,
                                   content_type='application/json; charset=UTF-8' if 'json' in kwargs else 'application/x-www-form-urlencoded; charset=UTF-8',
                                   proxies=settings.PROXY if self.info.get('proxy') else None)
            response = getattr(request, method + '_res')(url=url, **kwargs)
        # The transport jar owns Set-Cookie updates/deletions across redirects.
        self._refresh_cookies()
        return response

    def _request(self, method, url, **kwargs):
        response = self._fetch(method, url, **kwargs)
        if response is None:
            return None
        return LoginPage(decode_response(response), str(response.url), response.status_code)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def close(self):
        if self._owned_session is not None:
            self._owned_session.close()
            self._owned_session = None

    def get(self, url, *, referer=None, headers=None):
        kwargs = {'referer': referer} if referer is not None else {}
        if headers is not None:
            kwargs['headers'] = headers
        return self._request('get', url, **kwargs)

    def get_bytes(self, url, *, referer=None):
        response = self._fetch('get', url, referer=referer)
        if response is None or response.status_code != 200:
            raise ValueError('image unavailable')
        return response.content

    def post(self, url, *, data=None, json=None, headers=None, referer=None, allow_redirects=None):
        kwargs = {'referer': referer} if referer is not None else {}
        if allow_redirects is not None:
            kwargs['allow_redirects'] = allow_redirects
        if headers is not None:
            kwargs['headers'] = headers
        if json is not None:
            kwargs['json'] = json
        else:
            kwargs['data'] = data
        page = self._request('post', url, **kwargs)
        # 提交响应是验证码站唯一的失败现场（qnap 日志不落盘），留切片进 metadata。
        self.last_post = response_note(page)
        return page


def native_context(site, credential, info, lock, cancel):
    http = NativeHttpClient(credential, info)
    image_cache = {}
    def ocr(**kwargs):
        # 图片只取一次：识别引擎复用同一份字节，不另建会话下载。
        from ..helper.ocr_helper import recognize_captcha
        image_url = kwargs.pop('image_url', None)
        if image_url:
            key = (image_url, kwargs.get('referer'))
            if kwargs.get('engine') != 'ocrhelper' or key not in image_cache:
                image_cache.clear()
                image_cache[key] = ctx.http.get_bytes(image_url, referer=kwargs.get('referer'))
            kwargs['image_bytes'] = image_cache[key]
        cookie = '; '.join(f"{key}={value}" for key, value in http.cookies.items())
        return recognize_captcha(cookie=cookie, ua=browser_ua(info.get('ua')),
                                 proxy=info.get('proxy', False), timeout=20, **kwargs)
    def public_get(url, *, referer=None):
        from app.sdk.network import RequestUtils
        return RequestUtils(timeout=20, referer=referer).get_res(url=url)
    ctx = SignContext(site.id, credential, http,
                      page=None, ocr=ocr, site_lock=lock, cancel=cancel, public_get=public_get)
    return ctx

def off_loop(fn):
    """宿主可能在带事件循环的线程调用执行器；Playwright Sync 拒绝 loop 线程（探测复现）。

    检测到 running loop 时把整个执行体挪进独立线程（playwright 全生命周期同线程，
    mteam 先例 4.0.14 验证有效）；无 loop 的普通线程直接调用，零开销。
    """
    import asyncio
    import functools

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return fn(*args, **kwargs)
        return run_isolated(lambda: fn(*args, **kwargs))
    return wrapper


def _piggo_flow(runner, site, info, config, *, action, read_only=False, get_data=None, save_data=None):
    from types import SimpleNamespace
    from ..integrations.piggo import run_piggo
    get_data = get_data or getattr(runner, "get_data", None)
    save_data = save_data or getattr(runner, "save_data", None)
    def authenticated(result, cookies):
        persist_cookie_result(result, SimpleNamespace(cookies=cookies), site.id,
                              "password_login", get_data, save_data)
    return run_piggo(site, info, action=action, config=config, cancel=runner.stop,
                     read_only=read_only, authenticated=authenticated)


@off_loop
def run_native(runner, site, info, *, read_only=False, trigger='manual', context_factory=native_context, get_data=None, save_data=None, custom_cookie='', config=None):
    """Same site-level lock as legacy/login; every outcome gets one history entry."""
    try:
        from app.runtime.log import logger
    except Exception:
        from types import SimpleNamespace
        logger = SimpleNamespace(info=lambda *a, **k: None)

    def finish(result):
        result.site_id, result.run_id = site.id, str(uuid4())
        result.metadata.update(action='sign', trigger=trigger, read_only=read_only)
        if runner.history:
            runner.history(result)
        if runner.notify:
            runner.notify(result)
        logger.info(f"【PT 签到中心】{getattr(site, 'name', site.id)}（{site.id}）{read_only and '只读核验' or '签到'}结果：{getattr(result.status, 'value', result.status)} | {result.message}")
        return result

    if getattr(site, 'signin_capable', True) is False:
        result = SignResult.skipped('signin_not_applicable')
        result.metadata['reason'] = 'signin_not_applicable'
        return finish(result)

    info = {**info, 'impersonate': bool(getattr(site, 'impersonate', False) or info.get('impersonate'))}
    # 有效执行配置与 /sites、/stats 同源（siteconf.resolve）；云签能力来自显式声明，
    # 只有用户选择（site_cloudsign）且非只读核验才走云签；登录/核验永远走本地通道。
    flags = resolve_site_flags(site.id, config or {},
                               declared_emulate=bool(getattr(site, 'emulate', False)),
                               mp_proxy=bool(info.get('proxy')), mp_render=bool(info.get('render')))
    # 有效 proxy 必须同步进 info：NativeHttpClient 只读 info['proxy']（此前 site_proxy 覆盖对非仿真原生站失效）。
    info = {**info, 'proxy': flags['proxy']}
    with runner.locks.acquire((site.id, '')) as acquired:
        if not acquired:
            return finish(SignResult.skipped())
        if runner.stop.is_set():
            return finish(SignResult(SignStatus.CANCELLED, '已停止，未访问'))
        get_data = get_data or getattr(runner, 'get_data', None)
        save_data = save_data or getattr(runner, 'save_data', None)
        if site.id == "piggo":
            return finish(_piggo_flow(runner, site, info, config, action="sign",
                                      read_only=read_only, get_data=get_data, save_data=save_data))
        if site.id == "hdarea":
            # 官方 API 双通道：配置 hdarea_apikey 即走 REST API；未配置回退
            # generic form（Cookie 表单）通道，登录轨不受影响。
            apikey = str((config or {}).get('hdarea_apikey') or info.get('hdarea_apikey') or '').strip()
            if apikey:
                from ..integrations.hdarea import run_hdarea_api
                result = run_hdarea_api(site, info, config=config or {},
                                        cancel=runner.stop, read_only=read_only)
                result.metadata['transport'] = 'api'
                return finish(result)
        if site.id == "ptskit":
            # StageAbove 双通道：配置 ptskit_apikey 时走 Bearer API Token + 长效 stageabove_device；
            # 未配置回退 Cookie 换取 /session/token JWT。
            apikey = str((config or {}).get('ptskit_apikey') or info.get('ptskit_apikey') or '').strip()
            if apikey:
                from ..integrations.ptskit import run_ptskit_api
                result = run_ptskit_api(site, info, config=config or {},
                                        cancel=runner.stop, read_only=read_only,
                                        get_data=get_data, custom_cookie=custom_cookie,
                                        proxy=bool(flags.get('proxy')))
                result.metadata['transport'] = 'api'
                return finish(result)
        if site.id == "cangbao":
            # 藏宝阁双通道：配置 cangbao_apikey 时走 Bearer API Token（/api/v1/profile + /api/checkin）；
            # 未配置回退 Cookie 通道（/api/me + /api/checkin）。
            apikey = str((config or {}).get('cangbao_apikey') or info.get('cangbao_apikey') or '').strip()
            if apikey:
                from ..integrations.cangbao import run_cangbao_api
                result = run_cangbao_api(site, info, config=config or {},
                                         cancel=runner.stop, read_only=read_only)
                result.metadata['transport'] = 'api'
                return finish(result)
        attempted_cookie_sources = []
        result = SignResult(SignStatus.AUTH_FAILED, '缺少可用 Cookie')
        if flags['cloudsign_selected'] and not read_only:
            # 未配置不提交，归待处理；不计失败、不静默回退本地仿真。
            missing = cloudsign.missing_config(config or {})
            if missing:
                result = SignResult(SignStatus.PROTOCOL_PENDING, missing)
                result.metadata['transport'] = 'cloud'
                return finish(result)
        for credential in cookie_candidates(site.id, info, custom_cookie, get_data, site.url):
            attempted_cookie_sources.append(credential.source)
            session = None
            ctx = None
            try:
                if flags['cloudsign_selected'] and not read_only:
                    # 云签分流：整条签到流程替代，不启动本地浏览器，也不回退本地仿真
                    cloud = cloudsign.sign(site.id, site.url, credential.value, config or {})
                    result = SignResult(SignStatus(cloud.status), cloud.message)
                    result.metadata['transport'] = 'cloud'
                    # 只保存本次被云端验证的输入，不搬运绑定云端出口的挑战 Cookie。
                    persist_cookie_value(result, credential.value, site.id, credential.source, get_data, save_data)
                    if result.status != SignStatus.AUTH_FAILED:
                        break
                    continue
                session = None
                ctx = context_factory(site, credential, info, runner.locks, runner.stop)
                if site.id == "yzyy" and isinstance(ctx.http, NativeHttpClient):
                    import requests
                    session = requests.Session()
                    ctx.http.session = session
                ctx.http = native_cloak_client(site, ctx.http, info, config or {})
                ctx.get_data, ctx.save_data = get_data, save_data
                if read_only and site.id == "ptskit":
                    from ..integrations.ptskit import run_ptskit_cookie
                    result = run_ptskit_cookie(site, ctx, read_only=True)
                elif read_only and site.id == "cangbao":
                    result = site.read_status(ctx)
                elif read_only:
                    try:
                        page = ctx.http.get(urljoin(site.url, site.attendance_path))
                    except Exception:
                        page = None
                    if page_maintenance(page):
                        result = SignResult(SignStatus.MAINTENANCE, "维护中/已关闭")
                    elif not page_available(page):
                        result = SignResult(SignStatus.NETWORK_ERROR, '签到页面不可达')
                    else:
                        login = site.parse_login(page, site.credential)
                        result = (ctx.result(status='auth_failed', message=login.message)
                                  if login.status == 'auth_failed' else site.read_before(ctx, page))
                else:
                    result = site.signin(ctx)
                persist_cookie_result(result, ctx.http, site.id, credential.source, get_data, save_data)
                if isinstance(ctx.http, CloakHttpClient):
                    result.metadata['transport'] = 'cloak'
            except Exception as exc:
                result = SignResult(SignStatus.UNCONFIRMED, f'原生签到执行未确认：{type(exc).__name__} {str(exc)[:80]}'[:100])
            finally:
                if ctx is not None and isinstance(ctx.http, (NativeHttpClient, CloakHttpClient)):
                    try:
                        ctx.http.close()
                    except Exception:
                        pass  # Cleanup must not discard an already determined result.
                if session is not None:
                    try:
                        session.close()
                    except Exception:
                        pass
            # Never replay an uncertain submission or switch on a network failure.
            if result.status != SignStatus.AUTH_FAILED:
                break
        password_hook = _password_login_hook(site.id)
        if password_hook and not read_only and result.status == SignStatus.AUTH_FAILED:
            attempted_cookie_sources.append('password_login')
            session = None
            ctx = None
            try:
                ctx = context_factory(site, Credential('password_login', ''), info, runner.locks, runner.stop)
                ctx.get_data, ctx.save_data = get_data, save_data
                if isinstance(ctx.http, NativeHttpClient):
                    import requests
                    session = requests.Session()
                    ctx.http.session = session
                login = password_hook(ctx.http, {**info, **(config or {})})
                persist_cookie_result(login, ctx.http, site.id, 'password_login', get_data, save_data)
                if login.status == LoginStatus.LOGIN_OK:
                    ctx.http = native_cloak_client(site, ctx.http, info, config or {})
                    result = site.signin(ctx)
                    persist_cookie_result(result, ctx.http, site.id, 'password_login', get_data, save_data)
                else:
                    # 兜底登录未成功（认证失败/不可达/防护拦截）：保留登录结论与具体原因，
                    # 不再以凭据全源失效时的 AUTH_FAILED 覆盖，也不强行重跑签到。
                    result = SignResult(
                        SignStatus.AUTH_FAILED if login.status == LoginStatus.AUTH_FAILED else SignStatus.UNCONFIRMED,
                        f'{site.id} 账密兜底登录未成功：{login.message}')
            except Exception as exc:
                result = SignResult(SignStatus.UNCONFIRMED, f'原生签到执行未确认：{type(exc).__name__} {str(exc)[:80]}'[:100])
            finally:
                if ctx is not None and isinstance(ctx.http, (NativeHttpClient, CloakHttpClient)):
                    try:
                        ctx.http.close()
                    except Exception:
                        pass
                if session is not None:
                    try:
                        session.close()
                    except Exception:
                        pass
        result.metadata['cookie_sources'] = attempted_cookie_sources
        return finish(result)


def _password_login_hook(site_id):
    """Cookie 全源失效后的账密兜底登录 hook（yzyy=Discuz 表单、ourbits=NexusPHP 表单）。"""
    if site_id == 'yzyy':
        from ..integrations import yzyy
        return yzyy.login
    if site_id == 'ourbits':
        from ..integrations import ourbits as ourbits_login
        return ourbits_login.login
    return None


def load_cookie_table(get_data):
    """读取 Cookie 表：{site_id: {cookie, source, updated}}。"""
    if not callable(get_data):
        return {}
    cookie_table = get_data("cookies.table") or {}
    return dict(cookie_table) if isinstance(cookie_table, dict) else {}


def save_cookie_table(save_data, cookie_table):
    if callable(save_data):
        save_data("cookies.table", cookie_table)


def record_cookie(cookie_table, site_id, cookie, cookie_source):
    """Record a changed proven session without refreshing identical entries."""
    cookie = (cookie or "").strip()
    if not cookie:
        return cookie_table
    previous = cookie_table.get(str(site_id))
    if isinstance(previous, dict) and previous.get("cookie") == cookie and previous.get("source") == cookie_source:
        return cookie_table
    from datetime import datetime
    cookie_table[str(site_id)] = {"cookie": cookie, "source": cookie_source,
                                  "updated": datetime.now().isoformat()}
    return cookie_table


def cookie_candidates(site_id, info, custom_cookie, get_data, url=''):
    """Fetch CookieCloud only after all local candidates were rejected."""
    cookie_table = load_cookie_table(get_data)
    stored_cookie_entry = cookie_table.get(str(site_id))
    if not isinstance(stored_cookie_entry, dict):
        stored_cookie_entry = {}
    candidates = {
        'stored_cookie': stored_cookie_entry.get('cookie', ''),
        'managed_site': info.get('cookie') or '',
        'local_cookie': custom_cookie,
    }
    attempted_cookie_values = set()
    for cookie_source, cookie in candidates.items():
        if cookie and cookie not in attempted_cookie_values:
            attempted_cookie_values.add(cookie)
            yield Credential(cookie_source, cookie)
    lookup_urls = list(dict.fromkeys(u for u in (url, info.get('url')) if u))
    for lookup_url in lookup_urls:
        cloud = cookiecloud_candidate(lookup_url)
        if cloud.credential is not None and cloud.credential.value not in attempted_cookie_values:
            attempted_cookie_values.add(cloud.credential.value)
            yield cloud.credential


def persist_cookie_result(result, http, site_id, cookie_source, get_data, save_data):
    if not callable(save_data) or result.status not in ('login_ok', 'success', 'signed', 'already'):
        return
    # CloakHttpClient owns the browser, while its HTTP delegate owns the jar.
    cookie_jar = getattr(http, 'cookies', None)
    if cookie_jar is None and isinstance(http, CloakHttpClient):
        cookie_jar = http.http.cookies
    if not cookie_jar:
        return
    refreshed_cookie = '; '.join(f"{name}={value}" for name, value in cookie_jar.items())
    persist_cookie_value(result, refreshed_cookie, site_id, cookie_source, get_data, save_data)


def persist_cookie_value(result, cookie, site_id, cookie_source, get_data, save_data):
    """Persist only proven credentials; uncertain/failed results never overwrite the table."""
    if not callable(save_data) or result.status not in ("login_ok", "success", "signed", "already") or not cookie:
        return
    with _COOKIE_TABLE_LOCK:
        cookie_table = load_cookie_table(get_data)
        record_cookie(cookie_table, site_id, cookie, cookie_source)
        save_cookie_table(save_data, cookie_table)

def _run_after_login(site, client, info, result):
    """登录轨后置钩子：仅 LOGIN_OK 且客户端未关闭时调用站点的 after_login。

    返回消息片段（空 = 无需展示）；任何异常吞掉——附加领取失败不降级登录判定。
    """
    hook = getattr(site, 'after_login', None)
    if not callable(hook) or getattr(result, 'status', None) is not LoginStatus.LOGIN_OK:
        return ''
    if getattr(client, 'closed', False):
        return ''
    try:
        return hook(client, info) or ''
    except Exception:
        return ''

def read_login_twice(fetch_page, site, credential=None):
    """以明确首读短路；仅首读不确定时重读一次，避免瞬态页面误判。"""
    def read():
        import time as _time
        t0 = _time.monotonic()
        try:
            page = fetch_page()
        except Exception:
            return LoginResult(LoginStatus.UNCONFIRMED,
                               f'登录页面不可达（{_time.monotonic() - t0:.1f}s）')
        code = getattr(page, 'status_code', 200) or 0
        if code >= 400 or code == 0:
            detail = f'HTTP {code}' if code else '网络超时/无响应'
            return LoginResult(LoginStatus.UNCONFIRMED,
                               f'登录页面不可达：{detail}（{_time.monotonic() - t0:.1f}s）')
        try:
            return site.parse_login(page, credential) if credential is not None else site.parse_login(page)
        except Exception:
            return LoginResult(LoginStatus.UNCONFIRMED, '登录回读页面不可达')

    first = read()
    # 明确结果即是最终证据；只为不确定的首读补一次稳定性回读。
    if first.status in (LoginStatus.LOGIN_OK, LoginStatus.AUTH_FAILED):
        return first
    return read()

@off_loop
def run_native_login(runner, site, info, *, custom_cookie='', trigger='manual', credential_check=None, config=None):
    try:
        from app.runtime.log import logger
    except Exception:
        from types import SimpleNamespace
        logger = SimpleNamespace(info=lambda *a, **k: None)

    def finish(result):
        result.site_id, result.run_id = site.id, str(uuid4())
        result.metadata.update(action='login', trigger=trigger)
        if runner.history:
            runner.history(result)
        logger.info(f"【PT 签到中心】{getattr(site, 'name', site.id)}（{site.id}）模拟登录结果：{getattr(result.status, 'value', result.status)} | {result.message}")
        return result

    with runner.locks.acquire((site.id, '')) as acquired:
        if not acquired:
            return finish(SignResult.skipped())
        if runner.stop.is_set():
            return finish(SignResult(SignStatus.CANCELLED, '已停止，未访问'))
        if site.id == "piggo":
            return finish(_piggo_flow(runner, site, info, config, action="login"))
        if site.id == "mteam":
            # M-Team keeps browser storage_state, never the shared Cookie table.
            try:
                result = site.keepalive_login({**(config or {}), **info})
            except Exception:
                result = LoginResult(LoginStatus.UNCONFIRMED, "M-Team 保活登录未确认")
            result.metadata["transport"] = "cloak"
            return finish(result)
        if site.id == "hdarea":
            # API Key 探活：配置 hdarea_apikey 后登录轨改验账号+Key 通道健康
            #（API 不刷新站点动向、不续期 Web Cookie，语义是探活不是保活）；
            # 未配置 Key 保持 Cookie 模拟登录。
            apikey = str((config or {}).get('hdarea_apikey') or info.get('hdarea_apikey') or '').strip()
            if apikey:
                from ..integrations.hdarea import verify_hdarea_login
                result = verify_hdarea_login(site, info, config=config or {})
                result.metadata['transport'] = 'api'
                return finish(result)
        get_data = getattr(runner, 'get_data', None)
        save_data = getattr(runner, 'save_data', None)
        login_flags = resolve_site_flags(site.id, config or {},
                                           declared_emulate=bool(getattr(site, 'emulate', False)),
                                           mp_proxy=bool(info.get('proxy')), mp_render=bool(info.get('render')))
        info = {**info, 'proxy': login_flags['proxy'],
                'impersonate': bool(getattr(site, 'impersonate', False) or info.get('impersonate'))}
        if site.id == "ptskit":
            # StageAbove API Token 探活：检查 /api/auth/me 并提示 stageabove_device 就绪情况。
            apikey = str((config or {}).get('ptskit_apikey') or info.get('ptskit_apikey') or '').strip()
            if apikey:
                from ..integrations.ptskit import verify_ptskit_login
                result = verify_ptskit_login(site, info, config=config or {},
                                             get_data=get_data,
                                             custom_cookie=custom_cookie,
                                             proxy=login_flags['proxy'])
                result.metadata['transport'] = 'api'
                return finish(result)
        if site.id == "cangbao":
            # 藏宝阁 API Token 探活：校验 GET /api/v1/profile。
            apikey = str((config or {}).get('cangbao_apikey') or info.get('cangbao_apikey') or '').strip()
            if apikey:
                from ..integrations.cangbao import verify_cangbao_login
                result = verify_cangbao_login(site, info, config=config or {})
                result.metadata['transport'] = 'api'
                return finish(result)
        if site.credential.kind in ('api_key', 'password'):
            from ..integrations.login import CredentialLoginProtocol
            return finish(CredentialLoginProtocol(credential_check).login(info))
        if getattr(site, 'browser_login', False):
            # 会话绑定浏览器指纹的站点（如 FileList）：HTTP 重放 Cookie 必失败，不读 Cookie 表，
            # 用 CloakBrowser 真实浏览器带站点管理 Cookie（含有效代理）访问首页，以 logout 标记判定登录态。
            from .cloak import CloakSession, run_isolated
            from .siteconf import cloak_proxy
            url = info.get('url') or site.url
            raw = info.get('cookie') or custom_cookie or ''
            proxy = cloak_proxy(login_flags['proxy'], config)
            try:
                def verify_browser_login():
                    kwargs = {'url': url, 'cookie': raw}
                    if proxy:
                        kwargs['proxy'] = proxy
                    with CloakSession(**kwargs) as browser:
                        browser.goto(url)
                        body = browser.page.locator('body').inner_text()
                        return 'logout' in body.lower() or 'log out' in body.lower()
                if run_isolated(verify_browser_login):
                    return finish(LoginResult(LoginStatus.LOGIN_OK, '浏览器核验：已登录'))
                return finish(LoginResult(LoginStatus.AUTH_FAILED, 'Cookie 已失效（浏览器核验跳转登录页）'))
            except Exception as exc:
                return finish(LoginResult(LoginStatus.UNCONFIRMED, f'浏览器登录核验异常：{type(exc).__name__}'))
        attempted_cookie_sources = []
        result = LoginResult(LoginStatus.AUTH_FAILED, '缺少可用 Cookie')
        try:
            url = info.get('url') or site.url
            if urlsplit(url).scheme not in {'http', 'https'} or not urlsplit(url).hostname:
                return finish(LoginResult(LoginStatus.UNCONFIRMED, '登录站点地址未登记'))
            for credential in cookie_candidates(site.id, info, custom_cookie, get_data, url):
                attempted_cookie_sources.append(credential.source)
                client = NativeHttpClient(credential, info)
                client = native_cloak_client(site, client, info, config or {})
                try:
                    if site.id == 'yzyy':
                        from ..integrations import yzyy
                        result = yzyy.login(client, {})
                    elif site.id == 'ptskit':
                        from ..integrations.ptskit import verify_ptskit_cookie_login
                        result = verify_ptskit_cookie_login(site, client)
                    elif site.id == 'cangbao':
                        result = site.verify_login(client)
                    else:
                        result = read_login_twice(lambda: client.get(urljoin(url, '/')), site, site.credential)
                    persist_cookie_result(result, client, site.id, credential.source, get_data, save_data)
                    extra = _run_after_login(site, client, info, result)
                    if extra:
                        result.message = f"{result.message}，{extra}" if result.message else extra
                finally:
                    if isinstance(client, (NativeHttpClient, CloakHttpClient)):
                        try:
                            client.close()
                        except Exception:
                            pass
                if result.status != LoginStatus.AUTH_FAILED:
                    break
            password_hook = _password_login_hook(site.id)
            if password_hook and result.status == LoginStatus.AUTH_FAILED:
                attempted_cookie_sources.append('password_login')
                with NativeHttpClient(Credential('password_login', ''), info) as client:
                    result = password_hook(client, {**info, **(config or {})})
                    persist_cookie_result(result, client, site.id, 'password_login', get_data, save_data)
        except Exception as exc:
            result = LoginResult(LoginStatus.UNCONFIRMED, f'原生登录执行未确认：{type(exc).__name__} {str(exc)[:80]}'[:100])
        result.metadata['cookie_sources'] = attempted_cookie_sources
        return finish(result)


def run_integration(runner, site_id, name, info, config, action='sign', trigger='manual'):
    """Run an API integration with the normal site lock and history boundary."""
    from .credentials import Credential
    from ..integrations import rousi, sunnypt
    integration = {'rousi': rousi, 'sunnypt': sunnypt}[site_id]
    try:
        from app.runtime.log import logger
    except Exception:
        from types import SimpleNamespace
        logger = SimpleNamespace(info=lambda *a, **k: None)
    def finish(result):
        result.site_id, result.run_id = site_id, str(uuid4())
        result.metadata.update(action=action, trigger=trigger)
        if runner.history:
            runner.history(result)
        if runner.notify and action == 'sign':
            runner.notify(result)
        logger.info(f'【PT 签到中心】{name}（{site_id}）{action}结果：{getattr(result.status, "value", result.status)} | {result.message}')
        return result
    with runner.locks.acquire((site_id, '')) as acquired:
        if not acquired:
            return finish(SignResult.skipped())
        if runner.stop.is_set():
            return finish(SignResult(SignStatus.CANCELLED, '已停止，未访问'))
        get_data = getattr(runner, 'get_data', None)
        save_data = getattr(runner, 'save_data', None)
        del_data = getattr(runner, 'del_data', None)
        with _COOKIE_TABLE_LOCK:
            if callable(get_data) and callable(save_data) and not get_data('cookies.refreshed.migrated'):
                legacy_cookies = get_data('cookies.refreshed')
                cookie_table = load_cookie_table(get_data)
                for legacy_site_id, refreshed_cookie in (legacy_cookies.items() if isinstance(legacy_cookies, dict) else ()):
                    if not isinstance(refreshed_cookie, str):
                        continue
                    if legacy_site_id not in cookie_table:
                        record_cookie(cookie_table, legacy_site_id, refreshed_cookie, 'refreshed')
                if legacy_cookies is not None:
                    save_cookie_table(save_data, cookie_table)
                    if callable(del_data):
                        del_data('cookies.refreshed')
                    save_data('cookies.refreshed.migrated', True)
        attempted_cookie_sources = []
        credentials = {**info, **config}
        clients = []
        result = LoginResult(LoginStatus.AUTH_FAILED, '缺少可用 Cookie')
        try:
            if site_id == 'sunnypt':
                # SunnyPT authenticates with JWT, not Cookies; retain its protocol.
                http = NativeHttpClient(Credential('password_login', ''), info)
                clients.append(http)
                result = integration.login(http, credentials) if action == 'login' else integration.signin(http, credentials)
                if http.cookies:
                    attempted_cookie_sources.append('password_login')
                persist_cookie_result(result, http, site_id, 'password_login', get_data, save_data)
            else:
                candidates = cookie_candidates(site_id, info, '', get_data, getattr(integration, 'BASE', getattr(integration, 'API', '')))
                for credential in candidates:
                    attempted_cookie_sources.append(credential.source)
                    http = NativeHttpClient(credential, info)
                    clients.append(http)
                    # Exhaust Cookie sources before allowing account/password login.
                    result = integration.login(http, {}) if action == 'login' else integration.signin(http, {})
                    persist_cookie_result(result, http, site_id, credential.source, get_data, save_data)
                    if result.status != LoginStatus.AUTH_FAILED:
                        break
                if result.status == LoginStatus.AUTH_FAILED:
                    attempted_cookie_sources.append('password_login')
                    http = NativeHttpClient(Credential('password_login', ''), info)
                    clients.append(http)
                    result = integration.login(http, credentials)
                    persist_cookie_result(result, http, site_id, 'password_login', get_data, save_data)
                    if result.status == LoginStatus.LOGIN_OK and action != 'login':
                        result = integration.signin(http, {})
                        persist_cookie_result(result, http, site_id, 'password_login', get_data, save_data)
                    elif action != 'login':
                        result = SignResult(SignStatus(result.status.value), result.message)
        except Exception as exc:
            status = LoginStatus.UNCONFIRMED if action == 'login' else SignStatus.UNCONFIRMED
            result = LoginResult(status, '站点接口执行未确认') if action == 'login' else SignResult(status, '站点接口执行未确认')
            # 异常类型与受控摘要必须留痕：原先静默折叠成同一句话，协议变更/网络/数据格式错误无法区分。
            # MP 日志 INFO/WARNING 不落盘，history 与响应里的 metadata 是 qnap 上唯一可靠通道。
            result.metadata['integration_error'] = f"{type(exc).__name__}: {exc}"[:200]
            result.message = f"{result.message}（{type(exc).__name__}）"
        finally:
            for client in clients:
                client.close()
        result.metadata['cookie_sources'] = attempted_cookie_sources
        return finish(result)
