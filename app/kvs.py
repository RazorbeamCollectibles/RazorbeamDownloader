import urllib.parse


def _license_token(license_code: str) -> list[int]:
    license_code = license_code.replace("$", "")
    license_values = [int(char) for char in license_code]
    mod_license = license_code.replace("0", "1")
    center = len(mod_license) // 2
    front_half = int(mod_license[:center + 1])
    back_half = int(mod_license[center:])
    mod_license = str(4 * abs(front_half - back_half))[:center + 1]
    return [
        (license_values[index + offset] + current) % 10
        for index, current in enumerate(map(int, mod_license))
        for offset in range(4)
    ]


def real_url(video_url: str, license_code: str) -> str:
    if not video_url.startswith("function/0/"):
        return video_url

    parsed = urllib.parse.urlparse(video_url[len("function/0/"):])
    url_parts = parsed.path.split("/")
    if len(url_parts) < 4:
        return video_url

    hash_length = 32
    hash_value = url_parts[3][:hash_length]
    indices = list(range(hash_length))
    license_token = _license_token(license_code)

    accumulator = 0
    for source in reversed(range(hash_length)):
        accumulator += license_token[source]
        destination = (source + accumulator) % hash_length
        indices[source], indices[destination] = indices[destination], indices[source]

    url_parts[3] = "".join(hash_value[index] for index in indices) + url_parts[3][hash_length:]
    return urllib.parse.urlunparse(parsed._replace(path="/".join(url_parts)))
