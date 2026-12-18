from datetime import datetime, timezone

from ptnewswatch.core.models import SourceAuthMode, SourceKind, SourceSpec
from ptnewswatch.core.parsers.content import bbcode_to_text
from ptnewswatch.core.parsers.nexus_topic import (
    extract_previous_page_url,
    extract_v2_forum_target,
    extract_v2_last_page,
    parse_nexus_topic,
    parse_tjupt_v2_posts,
)

SOURCE = SourceSpec(
    "pter_digest", "pterclub", "PTER", SourceKind.NEXUS_TOPIC,
    "https://pterclub.net/forums.php?action=viewtopic&topicid=2327&page=last#last",
    SourceAuthMode.MP_SITE_COOKIE,
)

TJUPT_SOURCE = SourceSpec(
    "tjupt_digest", "tjupt", "TJUPT 开放注册汇总帖", SourceKind.NEXUS_TOPIC,
    "https://www.tjupt.org/forums.php?action=viewtopic&topicid=15461&page=last#last",
    SourceAuthMode.MP_SITE_COOKIE,
    site_domain="tjupt.org",
)


def test_parse_pter_style_header_and_body():
    html = '''<html><body><a href="?action=viewtopic&topicid=2327&page=9"><b>&lt;&lt;上一页</b></a>
    <div><table id="pid192995"><tr><td><a href="?page=p192995#pid192995">#192995</a>
    <span class="nowrap"><a href="userdetails.php?id=1">CrazyL</a></span>
    <span title="2026-08-18 15:55:00">15时前</span></td></tr></table></div>
    <table class="main post"><tr><td class="rowfollow">profile</td><td>动态消息正文</td></tr></table>
    </body></html>'''
    entries = parse_nexus_topic(html, SOURCE)
    assert len(entries) == 1
    assert entries[0].entry_id == "pter_digest:192995"
    assert entries[0].author == "CrazyL"
    assert entries[0].title == "动态消息正文"
    assert entries[0].content == ""
    assert entries[0].link.endswith("page=p192995#pid192995")
    assert extract_previous_page_url(html, SOURCE.url).endswith("page=9")


def test_parse_tjupt_text_timestamp():
    html = '''<div><table id="pid241231"><tr><td><a>#241231</a>
    <a href="userdetails.php?id=1">yang95</a> 2026-08-16 08:14:31</td></tr></table></div>
    <table class="main"><tr><td class="rowfollow">profile</td><td>NovaHD 开放注册</td></tr></table>'''
    entry = parse_nexus_topic(html, TJUPT_SOURCE)[0]
    assert entry.entry_id == "tjupt_digest:241231"
    assert entry.author == "yang95"
    assert entry.title == "NovaHD 开放注册"
    assert entry.content == ""


def test_parse_exact_post_body_excludes_profile_statistics_and_css():
    html = '''<html><body><div><table id="pid193040"><tr><td>
    <a href="userdetails.php?id=1">CrazyL</a>
    <span title="2026-08-20 08:06:00">刚刚</span></td></tr></table></div>
    <table class="main post"><tr>
      <td class="rowfollow">帖子：7129 上传：9.482 TB 下载：73.21 GB 分享率：132.615 做种积分: 847,609.7</td>
      <td class="rowfollow"><div id="pid193040body">
        <a href="https://www.tangpt.top/messages.php?id=1">https://www.tangpt.top/messages.php?id=1</a><br><br>
        1魔力起抽 仅限今明俩天<br>永V数量*77<br>永久彩虹*n<br>添加七夕勋章进奖池
      </div><style>ul.magic { display:none }</style><ul class="magic"><li>猫粮奖励</li></ul></td>
    </tr></table></body></html>'''
    entry = parse_nexus_topic(html, SOURCE)[0]
    assert entry.title == "1魔力起抽 仅限今明俩天"
    assert "https://www.tangpt.top/messages.php?id=1" in entry.content
    assert "永V数量*77" in entry.content
    assert "1魔力起抽" not in entry.content
    for unwanted in ("帖子：7129", "上传：", "分享率", "ul.magic", "猫粮奖励"):
        assert unwanted not in entry.content


def test_extract_v2_forum_target_and_last_page():
    assert extract_v2_forum_target("https://www.tjupt.org/v2/forum/t/15461") == ("topic", "15461")
    assert extract_v2_forum_target("https://www.tjupt.org/v2/forum/p/242484") == ("post", "242484")
    assert extract_v2_forum_target("https://www.tjupt.org/forums.php?action=viewtopic&topicid=15461") is None
    assert extract_v2_last_page({"meta": {"pagination": {"last_page": 31, "page": 1}}}) == 31
    assert extract_v2_last_page({}, fallback=5) == 5


def test_bbcode_to_text_preserves_non_tag_brackets_and_formats_quotes_links():
    raw = (
        "站点名称及类别：YemaPT 综合\r\n"
        "[b][YemaPT][/b] 限时开放注册\r\n"
        "[url=https://www.yemapt.org/]官网[/url]\r\n"
        "[img]https://img.example/1.png[/img]\r\n"
        "[quote]\r\n全站Free3天\r\n[/quote]\r\n"
        "[list][*]条目一[*]条目二[/list]"
    )
    text = bbcode_to_text(raw)
    assert "[YemaPT] 限时开放注册" in text
    assert "官网：https://www.yemapt.org/" in text
    assert "[图片]" in text
    assert "> 全站Free3天" in text
    assert "- 条目一" in text
    assert "- 条目二" in text
    assert "[b]" not in text and "[/quote]" not in text


def test_parse_tjupt_v2_posts_skips_deleted_and_keeps_entry_id_compat():
    payload = {
        "data": {
            "posts": [
                {
                    "id": 242484,
                    "author": {"id": 113057, "user": {"username": "失去的东西"}, "is_management_group": False},
                    "body": "站点名称及类别：动漫\r\n\r\n[quote]\r\n全站Free3天\r\n[/quote]",
                    "created_at": "2026-11-30 01:11:25",
                    "deleted": False,
                },
                {
                    "id": 242485,
                    "author": {"id": 1, "user": None, "is_management_group": True},
                    "body": "管理组公告正文",
                    "created_at": "2026-11-30 02:00:00",
                    "deleted": False,
                },
                {
                    "id": 242486,
                    "author": {"id": 2, "user": {"username": "ghost"}},
                    "body": "已删除帖子",
                    "created_at": "2026-11-30 03:00:00",
                    "deleted": True,
                },
            ]
        }
    }
    entries = parse_tjupt_v2_posts(payload, TJUPT_SOURCE, "https://www.tjupt.org")
    assert [e.entry_id for e in entries] == ["tjupt_digest:242484", "tjupt_digest:242485"]
    first = entries[0]
    assert first.author == "失去的东西"
    assert first.title == "站点名称及类别：动漫"
    assert "> 全站Free3天" in first.content
    assert first.link == "https://www.tjupt.org/v2/forum/p/242484"
    assert first.published_at == datetime(2026, 11, 29, 17, 11, 25, tzinfo=timezone.utc)
    assert entries[1].author == "管理组"

def test_tjupt_v2_preserves_hyphen_lines_inside_quote_and_ignores_bool_page():
    payload = {
        "data": {
            "posts": [{
                "id": 242484,
                "author": {"user": {"username": "失去的东西"}},
                "body": "站点名称及类别：动漫\r\n\r\n[quote]\r\n2026.11.29 - 庆祝bangumi数据库搭建成功\r\n1. 全站Free3天\r\n[/quote]",
                "created_at": "2026-11-30 01:11:25",
                "deleted": False,
            }]
        },
        "meta": {"pagination": {"last_page": True, "page": 2}},
    }
    assert extract_v2_last_page(payload) == 2
    entry = parse_tjupt_v2_posts(payload, TJUPT_SOURCE, "https://www.tjupt.org")[0]
    assert entry.content.splitlines() == [
        "> 2026.11.29 - 庆祝bangumi数据库搭建成功",
        "> 1. 全站Free3天",
    ]


def test_is_login_page_detects_v2_login_path():
    from ptnewswatch.core.parsers.nexus_topic import is_login_page

    assert is_login_page("https://www.tjupt.org/v2/login", "<html></html>") is True
    assert is_login_page("https://www.tjupt.org/v2/forum/t/15461", "<html></html>") is False
