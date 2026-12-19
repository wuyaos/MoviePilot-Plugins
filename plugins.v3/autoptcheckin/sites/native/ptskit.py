"""StageAbove（原 PTSKit）：Go + Vue SPA，REST API + PoW 签到。"""
from urllib.parse import urlsplit

from ...core.models import SignResult
from ...core.sitemodel import RecordSpec, SignContext, SiteModule
from ...integrations.ptskit import run_ptskit_cookie


class StageAbove(SiteModule):
    id = "ptskit"
    name = "StageAbove"
    url = "https://www.stageabove.top/"
    attendance_path = "/checkin"
    record_spec = RecordSpec(source="response_json", response_field="code", status_map={0: "signed"})

    @staticmethod
    def match(url: str) -> bool:
        host = (urlsplit(url if "://" in str(url or "") else "https://" + str(url or "")).hostname or "").lower()
        return host == "stageabove.top" or host.endswith(".stageabove.top") or host == "ptskit.org" or host.endswith(".ptskit.org")

    def signin(self, ctx: SignContext) -> SignResult:
        return run_ptskit_cookie(self, ctx)
