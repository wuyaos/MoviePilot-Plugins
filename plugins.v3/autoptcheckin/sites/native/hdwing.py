"""瓷器 / HDWinG：首页右上角 AJAX 签到（plugin_sign-in.php?cmd=signin，x-csrf 头）。

2026-12-20：hdchina.org 已 301 永久重定向至 hdwing.org，合并两站为单一模块（id=hdwing），
继承 ApiSignin 复用登录/维护/取消门控、只读核验与无条件首页回读。
"""
from urllib.parse import urljoin, urlsplit

from lxml import html

from ...core.api_signin import ApiSignin
from ...core.models import Evidence, SignResult, SignStatus
from ...core.nexus import SigninForm
from ...core.sitemodel import RecordSpec


class Hdwing(ApiSignin):
    id = "hdwing"
    name = "HDWinG"
    url = "https://hdwing.org/"
    attendance_path = "/index.php"
    record_spec = RecordSpec(source="response_json", response_field="state", status_map={"success": "signed"})
    pre_read_spec = RecordSpec('//a[@class="label label-default" and @href="#"]', {"已签到": "signed"})

    @staticmethod
    def match(url: str) -> bool:
        host = (urlsplit(url if "://" in str(url or "") else "https://" + str(url or "")).hostname or "").lower().removeprefix("www.")
        return host in {"hdwing.org", "hdchina.org"}

    def read_before(self, ctx, page) -> SignResult:
        # 优先使用精确 pre_read_spec（label-default「已签到」）；若站点换用右上角链接样式，
        # 仅在 do_signin 入口消失且顶部/按钮存在已签链接时判已签，避免被页脚/公告误命中。
        result = super().read_before(ctx, page)
        if result.status == SignStatus.ALREADY:
            return result
        text = (page.text or "") if page is not None else ""
        if not text:
            return result
        try:
            tree = html.fromstring(text)
        except Exception:
            return result
        if tree.xpath('//a[contains(@onclick, "do_signin")]'):
            return result
        signed_links = tree.xpath('//a[contains(normalize-space(.), "已签到") or contains(normalize-space(.), "已簽到")]')
        if signed_links:
            summary = " ".join(signed_links[0].itertext()).strip()
            return ctx.result(status=SignStatus.ALREADY, message=summary or "已签到",
                              evidence=Evidence(status="signed", raw_summary=summary))
        return result

    def discover_form(self, ctx, page):
        values = html.fromstring(page.text).xpath('//meta[@name="x-csrf"]/@content')
        if len(values) != 1 or not values[0]:
            return None
        return SigninForm(urljoin(self.url, "plugin_sign-in.php?cmd=signin"), [("csrf", values[0])])

    def perform_action(self, ctx, form):
        return ctx.http.post(
            form.action,
            data=form.data,
            headers={
                "Referer": urljoin(self.url, "/index.php"),
                "X-Requested-With": "XMLHttpRequest",
            },
        )