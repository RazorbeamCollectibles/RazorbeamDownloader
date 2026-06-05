import base64
import html
import re
import urllib.parse


def find_media_url(text: str, extensions: tuple[str, ...] = ("m3u8",)) -> str | None:
    extension_pattern = "|".join(re.escape(ext.lstrip(".")) for ext in extensions)
    match = re.search(
        rf"https?://[A-Za-z0-9._~:/?#\[\]@!$&()*+,;=%-]+?\.(?:{extension_pattern})"
        rf"[A-Za-z0-9._~:/?#\[\]@!$&()*+,;=%-]*",
        text,
        re.I,
    )
    return match.group(0) if match else None


def decode_base64ish_text(value: str) -> list[str]:
    raw = html.unescape(urllib.parse.unquote(value)).strip()
    if not raw:
        return []

    seeds = [raw, raw[::-1]]
    decoded_texts = []
    for seed in seeds:
        compact = re.sub(r"\s+", "", seed)
        if len(compact) < 12 or not re.fullmatch(r"[A-Za-z0-9_+/=-]+", compact):
            continue
        compact += "=" * (-len(compact) % 4)
        for decoder in (base64.b64decode, base64.urlsafe_b64decode):
            try:
                decoded = decoder(compact)
                text = decoded.decode("utf-8", errors="ignore")
            except Exception:
                continue
            decoded_texts.extend([text, text[::-1], urllib.parse.unquote(text), urllib.parse.unquote(text[::-1])])

    return list(dict.fromkeys(decoded_texts))


def decode_media_url_candidates(value: str, extensions: tuple[str, ...] = ("m3u8",)) -> list[str]:
    candidates = []
    raw = html.unescape(urllib.parse.unquote(value)).strip()
    for text in (raw, raw[::-1], *decode_base64ish_text(raw)):
        found = find_media_url(text, extensions)
        if found:
            candidates.append(normalize_hls_url(found) if "m3u8" in extensions else found)
    return list(dict.fromkeys(candidates))


def iter_string_values(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from iter_string_values(item)
    elif isinstance(value, list):
        for item in value:
            yield from iter_string_values(item)


def _decode_packer_token(token: str, base: int) -> int | None:
    try:
        value = 0
        for char in token.lower():
            if "0" <= char <= "9":
                digit = ord(char) - ord("0")
            elif "a" <= char <= "z":
                digit = ord(char) - ord("a") + 10
            else:
                return None
            if digit >= base:
                return None
            value = value * base + digit
        return value
    except Exception:
        return None


def unpack_packed_js_blocks(page: str) -> list[str]:
    unpacked = []
    pattern = re.compile(
        r"eval\(function\(p,a,c,k,e,d\).*?\}\('(?P<p>.*?)',(?P<a>\d+),(?P<c>\d+),'(?P<k>.*?)'\.split\('\|'\)",
        re.S,
    )
    for match in pattern.finditer(page):
        try:
            payload = match.group("p").encode("utf-8").decode("unicode_escape")
            base = int(match.group("a"))
            words = match.group("k").split("|")

            def replace_token(token_match):
                index = _decode_packer_token(token_match.group(0), base)
                if index is None or index >= len(words) or not words[index]:
                    return token_match.group(0)
                return words[index]

            unpacked.append(re.sub(r"\b[0-9a-zA-Z]+\b", replace_token, payload))
        except Exception:
            continue
    return unpacked


def normalize_hls_url(url: str) -> str:
    parsed = urllib.parse.urlsplit(url)
    query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
    sig2 = query.get("sig2", [""])[0]
    sig2_match = re.match(r"[A-Za-z0-9]{16}", sig2)
    if sig2_match:
        query["sig2"] = [sig2_match.group(0)]
    normalized_query = urllib.parse.urlencode({key: values[0] for key, values in query.items()})
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path, normalized_query, ""))
