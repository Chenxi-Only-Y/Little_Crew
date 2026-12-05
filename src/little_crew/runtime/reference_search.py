"""Search the web for reference material and import selected result images."""

from __future__ import annotations

import base64
import json
import re
from html import unescape
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener

from little_crew import net
from little_crew.config import env_value
from little_crew.runtime.node_workflow_media import MAX_FRAME_BYTES, save_frame

_COUNT = 12
_BRAVE = "https://api.search.brave.com/res/v1"


class ReferenceSearchUnavailable(RuntimeError):
    """An external service could not return usable results."""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _get(url: str, limit: int, headers: dict[str, str] | None = None) -> bytes:
    request = Request(url, headers={"User-Agent": "LittleCrew/0.9 (https://littlecrew.local)", **(headers or {})})
    opener = build_opener(_NoRedirect(), HTTPSHandler(context=net.ssl_context()))
    try:
        with opener.open(request, timeout=12) as response:
            return response.read(limit + 1)
    except HTTPError as exc:
        if exc.code in (401, 403) and headers and "X-Subscription-Token" in headers:
            raise ReferenceSearchUnavailable("Brave Search 拒绝了请求，请检查 API 密钥和搜索权限。") from exc
        if exc.code == 429:
            raise ReferenceSearchUnavailable("搜索服务当前请求过多，请稍后再试。") from exc
        raise ReferenceSearchUnavailable(f"参考资料服务返回 HTTP {exc.code}。") from exc
    except OSError as exc:
        raise ReferenceSearchUnavailable("连接参考资料服务失败，请检查网络后重试。") from exc


def _json(url: str, params: dict, **headers: str) -> dict:
    limit = 1024 * 1024
    body = _get(f"{url}?{urlencode(params)}", limit, headers)
    try:
        result = json.loads(body) if len(body) <= limit else None
    except (UnicodeError, ValueError):
        result = None
    if not isinstance(result, dict) or "error" in result:
        raise ReferenceSearchUnavailable("搜索服务返回了无法读取的结果。")
    return result


def _web_url(value: object) -> str:
    if not isinstance(value, str) or len(value) > 4096 or any(c.isspace() or c == "\\" for c in value):
        return ""
    try:
        url = urlsplit(value)
        if url.scheme in ("http", "https") and url.hostname and url.username is None:
            return value
    except ValueError:
        pass
    return ""


def _image_url(value: object) -> str:
    url = urlsplit(_web_url(value))
    # Only provider-hosted copies can be fetched by the local service.
    if url.scheme != "https" or url.netloc not in ("imgs.search.brave.com", "thumb.wikimedia.org", "upload.wikimedia.org"):
        return ""
    return url.geturl()


def _result(title: str, url: object, *, image: object = None, description: str = "") -> dict | None:
    source = _web_url(url)
    thumbnail = _image_url(image)
    if not source or (image is not None and not thumbnail):
        return None
    return {"title": unescape(title)[:300] or urlsplit(source).hostname,
            "url": source, "image": thumbnail,
            "description": unescape(re.sub(r"<[^>]*>", "", description))[:500]}


def _brave(query: str, kind: str, key: str) -> list[dict | None]:
    path = "images" if kind == "image" else "web"
    params = {"q": query, "count": _COUNT, "safesearch": "strict"}
    if kind == "web":
        params.update(result_filter="web", text_decorations="false")
    data = _json(f"{_BRAVE}/{path}/search", params, **{"X-Subscription-Token": key})
    if kind == "image":
        return [_result(row.get("title") or "", row.get("url"), image=(row.get("thumbnail") or {}).get("src", ""))
                for row in data.get("results", [])]
    return [_result(row.get("title") or "", row.get("url"), description=row.get("description") or "")
            for row in (data.get("web") or {}).get("results", [])]


def _wikimedia(query: str, kind: str) -> list[dict | None]:
    params = {"action": "query", "format": "json", "formatversion": 2}
    if kind == "image":
        data = _json("https://commons.wikimedia.org/w/api.php", {
            **params, "generator": "search", "gsrsearch": f"{query} filetype:bitmap", "gsrnamespace": 6,
            "gsrlimit": _COUNT, "prop": "imageinfo", "iiprop": "url", "iiurlwidth": 960,
        })
        pages = sorted((data.get("query") or {}).get("pages", []), key=lambda page: page.get("index", 0))
        return [_result(page["title"].removeprefix("File:"), info.get("descriptionurl"),
                        image=info.get("thumburl") or info.get("url", ""))
                for page in pages for info in page.get("imageinfo", [])]
    language = "zh" if re.search(r"[\u3400-\u9fff]", query) else "en"
    domain = f"https://{language}.wikipedia.org"
    data = _json(f"{domain}/w/api.php", {**params, "list": "search", "srsearch": query, "srlimit": _COUNT})
    return [_result(row["title"], f"{domain}/?curid={row['pageid']}", description=row.get("snippet") or "")
            for row in (data.get("query") or {}).get("search", [])]


def search(query: object, kind: object) -> dict:
    if not isinstance(query, str) or not 0 < len(query.strip()) <= 240 or kind not in ("web", "image"):
        raise ValueError("请输入 1–240 字的搜索词，并选择网页或图片。")
    query = query.strip()
    key = env_value("BRAVE_SEARCH_API_KEY").strip()
    try:
        rows = _brave(query, kind, key) if key else _wikimedia(query, kind)
    except (AttributeError, IndexError, KeyError, TypeError) as exc:
        raise ReferenceSearchUnavailable("搜索服务返回了无法读取的结果。") from exc
    hits = {row["image"] or row["url"]: row for row in rows if row}
    return {"provider": "brave" if key else "wikimedia", "results": list(hits.values())[:_COUNT]}


def import_image(root: Path, image: object) -> str:
    url = _image_url(image)
    if not url:
        raise ValueError("请从搜索结果选用参考图。")
    data = _get(url, MAX_FRAME_BYTES)
    if not data or len(data) > MAX_FRAME_BYTES:
        raise ValueError("参考图为空或超过 6 MB，请选择其他图片。")
    return save_frame(root, base64.b64encode(data).decode("ascii"))
