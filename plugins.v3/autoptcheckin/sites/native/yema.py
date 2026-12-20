"""YemaPT page-action sign-in using the shared CloakBrowser flow."""
from ...core.nexus import PageActionSignin
from ...core.sitemodel import RecordSpec


class YemaPT(PageActionSignin):
    id = "yema"
    name = "YemaPT"
    url = "https://www.yemapt.org/"
    attendance_path = "/#/user/growth"
    cloak_steps = ("altcha", "sign_button")
    emulate = True
    slow = True
    slow_timeout = 90000
    record_spec = RecordSpec(
        # 2026-12-20 实测：成长页同时存在「签到规则」链接按钮与「今日已签到，明天见」主按钮，需排除「规则」。
        '//button[contains(., "签到") and not(contains(., "规则"))]',
        {'今日已签到': 'signed', '已签到': 'signed', '已签过到': 'signed',
         '签到成功': 'signed', '签到已得': 'signed', '立即签到': 'unsigned'},
    )
