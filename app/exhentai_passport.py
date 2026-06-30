from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


SOURCE_HOSTS = {"forums.e-hentai.org", "e-hentai.org"}
EXHENTAI_HOSTS = {"exhentai.org"}
PASSPORT_NAMES = {"ipb_member_id", "ipb_pass_hash"}
STALE_EXHENTAI_NAMES = PASSPORT_NAMES | {"yay"}


@dataclass(frozen=True)
class PassportSyncResult:
    status: str
    changed: bool = False
    message: str = ""

    @property
    def ok(self) -> bool:
        return self.status in {"synced", "already_synced"}


@dataclass(frozen=True)
class _CookieLine:
    raw: str
    prefix: str
    domain: str
    include_subdomains: str
    path: str
    secure: str
    expires: str
    name: str
    value: str

    @property
    def normalized_domain(self) -> str:
        return self.domain.lstrip(".").lower()

    @classmethod
    def parse(cls, line: str) -> "_CookieLine | None":
        text = line.rstrip("\r\n")
        prefix = ""
        data = text
        if data.startswith("#HttpOnly_"):
            prefix = "#HttpOnly_"
            data = data[len(prefix):]
        elif data.startswith("#") or not data.strip():
            return None
        parts = data.split("\t")
        if len(parts) != 7:
            return None
        return cls(
            raw=text,
            prefix=prefix,
            domain=parts[0],
            include_subdomains=parts[1],
            path=parts[2],
            secure=parts[3],
            expires=parts[4],
            name=parts[5],
            value=parts[6],
        )

    def with_exhentai_domain(self) -> str:
        return "\t".join((
            ".exhentai.org",
            "TRUE",
            self.path or "/",
            self.secure or "FALSE",
            self.expires or "0",
            self.name,
            self.value,
        ))


def sync_exhentai_passport_cookie_file(cookie_path: str | Path | None) -> PassportSyncResult:
    """Copy forum login cookies into the ExHentai cookie scope.

    Mirrors the public ExHentai Passport extension behavior without modifying a
    browser profile: remove stale ExHentai auth cookies from the exported
    Netscape cookie file, then add the valid forum member id/pass hash cookies
    for .exhentai.org.
    """
    if not cookie_path:
        return PassportSyncResult("missing", False, "No cookie file selected.")
    path = Path(cookie_path)
    if not path.is_file():
        return PassportSyncResult("missing", False, "Cookie file not found.")

    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as exc:
        return PassportSyncResult("error", False, f"Could not read cookie file: {exc}")

    forum_cookies: dict[str, _CookieLine] = {}
    existing_exhentai: dict[str, str] = {}
    filtered_lines: list[str] = []
    removed_stale = False

    for line in lines:
        parsed = _CookieLine.parse(line)
        if parsed is None:
            filtered_lines.append(line)
            continue

        host = parsed.normalized_domain
        name = parsed.name
        if host in SOURCE_HOSTS and name in PASSPORT_NAMES:
            forum_cookies[name] = parsed
        if host in EXHENTAI_HOSTS and name in PASSPORT_NAMES:
            existing_exhentai[name] = parsed.value
        if host in EXHENTAI_HOSTS and name in STALE_EXHENTAI_NAMES:
            removed_stale = True
            continue
        filtered_lines.append(line)

    missing = sorted(PASSPORT_NAMES - set(forum_cookies))
    if missing:
        return PassportSyncResult(
            "missing_forum_cookies",
            False,
            "Forum login cookies not found. Log into the E-Hentai forums, refresh cookies, then retry.",
        )

    if any(not forum_cookies[name].value or forum_cookies[name].value == "0" for name in PASSPORT_NAMES):
        return PassportSyncResult(
            "invalid_forum_cookies",
            False,
            "Forum login cookies are invalid. Log into the E-Hentai forums again.",
        )

    desired = {name: forum_cookies[name].value for name in PASSPORT_NAMES}
    already_synced = existing_exhentai == desired and not removed_stale
    if already_synced:
        return PassportSyncResult("already_synced", False, "ExHentai passport cookies already synced.")

    for name in ("ipb_member_id", "ipb_pass_hash"):
        filtered_lines.append(forum_cookies[name].with_exhentai_domain())

    try:
        path.write_text("\n".join(filtered_lines) + "\n", encoding="utf-8")
    except OSError as exc:
        return PassportSyncResult("error", False, f"Could not update cookie file: {exc}")

    return PassportSyncResult(
        "synced",
        True,
        "ExHentai passport: forum login cookies copied to ExHentai cookie scope.",
    )
