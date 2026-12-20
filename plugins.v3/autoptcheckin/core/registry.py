"""发现适配器元数据；导入期间不实例化适配器、不发送站点请求。"""
from copy import deepcopy
import importlib
import inspect
import json
import logging
import pkgutil
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit
from .sitemodel import SiteModule
from . import cloudsign
from .credentials import CredentialSpec, cookiecloud_groups_cached, cookiecloud_has_url
from ..integrations.rousi import ROUSI_CREDENTIALS
from ..integrations.sunnypt import SUNNYPT_CREDENTIALS
from ..integrations.rousi import BASE as ROUSI_BASE
from ..integrations.sunnypt import API as SUNNYPT_API


_MATCHERS = {}
_NATIVE_MODULES = {}
# 合并/改名站点别名：兼容老配置键、单站接口参数及历史引用。
SITE_ALIASES = {"hdchina": "hdwing"}
# 无需 MP 站点管理即可独立凭据运行的站点（纯账密集成 + 账密兜底/官方 API 独立站）。
STANDALONE_CAPABLE_SITES = frozenset({"rousi", "sunnypt", "mteam", "piggo", "yzyy", "ourbits", "hdarea"})

def hostname(value):
    return (urlsplit(value if '://' in value else 'https://' + str(value or '')).hostname or '').lower().removeprefix('www.')


def managed_site(site_id):
    from app.db.oper import SiteOper
    get_registry()
    match = _MATCHERS.get(site_id)
    for site in SiteOper().list_order_by_pri():
        if (match and match(site.url)) or (not match and hostname(site.url) == hostname(site_id)):
            return {key: getattr(site, key, None) for key in ('name', 'url', 'cookie', 'ua', 'proxy', 'render')}
    return {}


def site_id_for_domain(value):
    _discovery()
    if value in SITE_ALIASES:
        return SITE_ALIASES[value]
    normalized = hostname(value)
    for site_id, module in _NATIVE_MODULES.items():
        if value == site_id or (module.url and hostname(module.url) == normalized):
            return site_id
    if value in ('rousi', 'sunnypt'):
        return value
    for site_id, matcher in _MATCHERS.items():
        if value == site_id:
            return site_id
        try:
            if matcher(value if '://' in str(value) else 'https://' + str(value)):
                return site_id
        except Exception:
            continue
    return None

def credential(spec: CredentialSpec) -> dict:
    return {"kind": spec.kind, "sources": list(spec.cookie_sources), "refresh": spec.refresh}

def shield_of(cls):
    """站点徽标：CF 盾仿真站=cloud，其余仿真站=emulate，非仿真站=None。"""
    if not getattr(cls, 'emulate', False):
        return None
    return 'cloud' if 'human_verify' in tuple(getattr(cls, 'cloak_steps', ()) or ()) else 'emulate'

def discover_sites(package_name: str | None = None) -> dict:
    package_name = package_name or __package__.rsplit(".", 1)[0] + ".sites"
    sites, skipped = [], []
    package = None
    for candidate in (package_name, "app.plugins." + package_name):
        try:
            package = importlib.import_module(candidate)
            package_name = candidate
            break
        except Exception as exc:
            skipped.append({"module": candidate, "error": type(exc).__name__})
    native_path = Path(package.__file__).parent / "native" if package else None
    if native_path and native_path.is_dir():
        for info in pkgutil.iter_modules([str(native_path)]):
            module_name = f"{package_name}.native.{info.name}"
            try:
                module = importlib.import_module(module_name)
                for _, cls in inspect.getmembers(module, inspect.isclass):
                    if cls.__module__ != module_name or not issubclass(cls, SiteModule) or inspect.isabstract(cls):
                        continue
                    _NATIVE_MODULES[cls.id] = cls
                    if cls.url:
                        matcher = cls.match if callable(getattr(cls, 'match', None)) else (lambda url, base=cls.url: hostname(url) == hostname(base))
                        _MATCHERS[cls.id] = matcher
                    sites = [item for item in sites if item['id'] != cls.id]
                    sites.append({'id': cls.id, 'name': cls.name, 'native': True,
                                  'login_capable': cls.login_capable, 'url': cls.url or '', 'credential': credential(cls.credential),
                                  'cf': 'unknown' if cls.cf is None else cls.cf, 'source': '插件适配', 'impersonate': bool(getattr(cls, 'impersonate', False)), 'hook_implemented': bool(getattr(cls, 'hook_implemented', True)),
                                  'emulate': bool(getattr(cls, 'emulate', False)), 'notice': getattr(cls, 'login_notice', '') or getattr(cls, 'signin_note', '') or '',
                                  'site_closed': bool(getattr(cls, 'site_closed', False)),
                                  # Capability is code support, never the effective emulate selection.
                                  'emulate_capable': bool(getattr(cls, 'cloak_steps', ())) or callable(getattr(cls, 'keepalive_login', None)),
                                  'cloudsign_capable': cloudsign.enabled(cls.id),
                                  'shield': shield_of(cls)})
            except Exception as exc:
                skipped.append({'module': module_name, 'error': type(exc).__name__})
    adapter_count = len(sites)
    _MATCHERS['rousi'] = lambda url: hostname(url) == hostname(ROUSI_BASE)
    _MATCHERS['sunnypt'] = lambda url: hostname(url) in {hostname(SUNNYPT_API), 'sunnypt.top'}
    for site_id, name, spec in (("rousi", "肉丝 PeerGo", ROUSI_CREDENTIALS),
                                ("sunnypt", "SunnyPT", SUNNYPT_CREDENTIALS)):
        sites.append({"id": site_id, "name": name, "native": False, "login_capable": True,
                      "credential": credential(spec), "cf": "unknown", "source": "插件适配",
                      "emulate_capable": False, "cloudsign_capable": False})
    for item in sites:
        # 能力即声明：mteam 保活语义、chdbits/tjupt 答题风险（仅登录）由各模块显式声明
        # signin_capable=False/signin_note，registry 不再做复合规则推断。
        item['signin_capable'] = (bool(getattr(_NATIVE_MODULES[item['id']], 'signin_capable', True))
                                  if item.get('native') else True)
        if item.get('native'):
            note = getattr(_NATIVE_MODULES[item['id']], 'signin_note', '')
            if note:
                item['signin_note'] = note
    for item in skipped:
        logging.getLogger(__name__).warning("跳过原生站点模块 %s (%s)", item["module"], item["error"])
    return {"sites": sorted(sites, key=lambda item: item["id"]), "skipped": skipped,
            "sources": {"adapters": adapter_count, "integrations": 2}}


@lru_cache(maxsize=1)
def _discovery() -> dict:
    return discover_sites()


def managed_sites():
    """仅读取宿主登记名及已缓存图标，不获取远程 favicon。"""
    try:
        from app.db.oper import SiteOper
        oper = SiteOper()
        rows = []
        for site in oper.list_order_by_pri():
            icon = oper.get_icon_by_domain(site.domain)
            cached = getattr(icon, 'base64', '') or ''
            rows.append({'url': site.url, 'name': site.name,
                         'icon': cached if cached.startswith('data:image/') else '',
                         'proxy': bool(getattr(site, 'proxy', 0)), 'render': bool(getattr(site, 'render', 0))})
        return rows
    except ImportError:
        return []


def builtin_site_ids() -> set:
    """内置站点 ID（native 模块 + 集成站）；清 custom 覆盖脏项时不得误清这些 ID。"""
    _discovery()
    return set(_NATIVE_MODULES) | {'rousi', 'sunnypt'}


def get_native_module(site_id):
    _discovery()
    canonical = SITE_ALIASES.get(site_id, site_id)
    return _NATIVE_MODULES[canonical]()


def get_registry(custom_sites_data=None, sign_sites=None, stored_cookie_ids=None) -> dict:
    registry = deepcopy(_discovery())
    try:
        managed = managed_sites()
    except Exception:
        logging.getLogger(__name__).warning('无法读取站点管理来源，保留插件适配标记')
        managed = []
    for site in registry['sites']:
        site['icon'] = ''
        match = _MATCHERS.get(site['id'])
        if not match:
            continue
        try:
            registered = next((item for item in managed if match(item['url'])), None)
            if registered:
                site['source'] = 'MP 站点'
                site['name'] = registered['name'] or site['name']
                site['icon'] = registered['icon']
                site['mp_proxy'] = bool(registered.get('proxy'))
                site['mp_render'] = bool(registered.get('render'))
        except Exception:
            logging.getLogger(__name__).warning('站点来源匹配失败：%s', site['id'])
    known = {site['id'] for site in registry['sites']}

    def _host(url):
        try:
            return (urlsplit(url or '').hostname or '').lower().removeprefix('www.')
        except Exception:
            return ''
    known_hosts = {host for host in (_host(site.get('url')) for site in registry['sites']) if host}
    custom_sign = None if sign_sites is None else {str(s) for s in sign_sites}
    custom_urls = []
    custom_hosts = set()
    for item in custom_sites_data or []:
        if not isinstance(item, dict) or not item.get('id') or item['id'] in known:
            continue
        item_url = item.get('url', '')
        host = _host(item_url)
        if item_url:
            custom_urls.append(item_url)
        if host:
            custom_hosts.add(host)
        # 与适配器/宿主站点同域的自定义条目不再单列为自定义站点，
        # 仅作为该域名的凭据/配置来源（执行链按域名桥接 custom_cookie）。
        if host and host in known_hosts:
            continue
        registry['sites'].append({'id': item['id'], 'name': item.get('name', ''),
            'url': item_url, 'emulate': bool(item.get('emulate', False)),
            'source': '自定义站点', 'icon': '', 'native': False,
            'login_capable': True,
            'signin_capable': (True if custom_sign is None else str(item['id']) in custom_sign),
            'emulate_capable': False, 'cloudsign_capable': False,
            'credential': credential(CredentialSpec()), 'cf': 'unknown',
            'shield': 'emulate' if bool(item.get('emulate', False)) else None})
        known.add(item['id'])
    stored_ids = {str(s) for s in (stored_cookie_ids or ())}
    cc_groups = None
    cc_loaded = False
    for site in registry['sites']:
        sid = str(site.get('id', ''))
        closed = bool(site.get('site_closed')) or (
            site.get('signin_capable') is False and site.get('login_capable') is False
        )
        standalone = bool(site.get('standalone_capable')) or (sid in STANDALONE_CAPABLE_SITES)
        mp_configured = site.get('source') == 'MP 站点'
        is_custom = site.get('source') == '自定义站点'
        site_host = _host(site.get('url'))
        match_fn = _MATCHERS.get(sid)
        custom_configured = (
            (bool(site_host) and site_host in custom_hosts)
            or (callable(match_fn) and any(match_fn(u) for u in custom_urls))
        )
        stored_configured = sid in stored_ids
        cookiecloud_configured = False
        if not closed and not (mp_configured or is_custom or custom_configured or standalone or stored_configured):
            if not cc_loaded:
                cc_groups = cookiecloud_groups_cached()
                cc_loaded = True
            if cc_groups:
                candidate_urls = [site.get('url', '')]
                if site.get('url_aliases'):
                    candidate_urls.extend(site.get('url_aliases') or ())
                cookiecloud_configured = any(cookiecloud_has_url(u, cc_groups) for u in candidate_urls if u)
        site['site_closed'] = closed
        site['standalone_capable'] = standalone
        site['mp_configured'] = mp_configured
        site['custom_configured'] = custom_configured
        site['cookiecloud_configured'] = cookiecloud_configured
        site['stored_cookie_configured'] = stored_configured
        if closed:
            site['site_status'] = 'closed'
            site['selectable'] = False
        elif mp_configured or is_custom or custom_configured or standalone or cookiecloud_configured or stored_configured:
            site['site_status'] = 'ready'
            site['selectable'] = True
        else:
            site['site_status'] = 'unconfigured'
            site['selectable'] = False
    return registry
