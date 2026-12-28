"""ComfyUI 설정에서 모드, 유저 아이디, 작가 태그 @, 자동완성 켜고 끄기를 읽는다 (DESIGN 8절 "설정").

프론트가 `user/<사용자>/comfy.settings.json`에 저장하고, 기본값은 바꾸기 전까지 파일에 없다.
그래서 기본값은 web/wakaaka.js의 defaultValue와 같게 여기에도 둔다.

서버 주소는 고정이고 ComfyUI를 띄우는 쪽의 환경 변수 WAKAAKA_SERVER_URL로만 바꾼다. ComfyUI 설정은 접속한 사람 누구나 바꿀 수 있어서,
거기서 주소를 받으면 이 PC가 내부망의 다른 주소로 요청을 보내게 할 수 있다(SSRF).
"""

import json
import os
import re
from urllib.parse import urlsplit

MODE_KEY = "Wakaaka.Mode"
USER_KEY = "Wakaaka.UserId"
ARTIST_AT_KEY = "Wakaaka.ArtistAt"
TAG_AC_KEY = "Wakaaka.TagAutocomplete"
WILDCARD_AC_KEY = "Wakaaka.WildcardAutocomplete"
USER_ID = re.compile(r"[A-Za-z0-9_-]{3,32}")  # DESIGN 9절 아이디 규칙
MODES = ("local", "server")
DEFAULT_MODE = "server"
DEFAULT_URL = "https://wakaaka.baepoyong.com"
URL_ENV = "WAKAAKA_SERVER_URL"


class Settings:
    def __init__(self, mode=DEFAULT_MODE, url=DEFAULT_URL, user_id="", artist_at=False, tag_autocomplete=True, wildcard_autocomplete=True):
        self.mode = mode if mode in MODES else DEFAULT_MODE
        self.raw_url = url
        self.url = normalize_url(url)  # None이면 환경 변수가 틀렸다
        self.raw_user = user_id if isinstance(user_id, str) else ""
        u = self.raw_user.strip(" \t\r\n")
        self.user = u if USER_ID.fullmatch(u) else None  # None: 비었거나 형식이 틀림
        self.artist_at = artist_at is True
        # 기본 켜짐(web/wakaaka.js와 같다). 불리언 false일 때만 끈다: 틀린 값은 기본값으로 본다
        self.tag_autocomplete = tag_autocomplete is not False
        self.wildcard_autocomplete = wildcard_autocomplete is not False

    def __repr__(self):
        return f"Settings(mode={self.mode!r}, url={self.url!r}, user={self.user!r}, artist_at={self.artist_at!r}, tag_ac={self.tag_autocomplete!r}, wildcard_ac={self.wildcard_autocomplete!r})"


def normalize_url(s):
    """http(s) 주소만 받는다. 끝의 /를 떼고, 쿼리·조각·사용자 정보가 있으면 None.

    urllib은 file:// 등도 열 수 있으므로 여기서 막는다.
    """
    if not isinstance(s, str):
        return None
    s = s.strip()
    try:
        p = urlsplit(s)
        p.port  # noqa: B018 - 잘못된 포트면 ValueError
    except ValueError:
        return None
    if p.scheme not in ("http", "https") or not p.hostname or p.username or p.password or p.query or p.fragment:
        return None
    return s.rstrip("/")


def server_url():
    return os.environ.get(URL_ENV, "").strip() or DEFAULT_URL


def load(settings_path):
    """설정 파일을 읽는다. 없거나 깨졌으면 기본값. 서버 주소는 파일에서 읽지 않는다."""
    data = {}
    try:
        with open(settings_path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError, RecursionError):
        pass
    if not isinstance(data, dict):
        data = {}
    return Settings(data.get(MODE_KEY, DEFAULT_MODE), server_url(), data.get(USER_KEY, ""), data.get(ARTIST_AT_KEY, False),
                    data.get(TAG_AC_KEY, True), data.get(WILDCARD_AC_KEY, True))


def settings_path(user_dir, user="default"):
    return os.path.join(user_dir, user, "comfy.settings.json")
