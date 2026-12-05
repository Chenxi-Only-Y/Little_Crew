import io

from PIL import Image

from little_crew.api.server import ApiServer
from little_crew.runtime import reference_search
from little_crew.runtime.node_workflow_media import frame_path


def test_image_search_imports_a_workflow_reference(tmp_path, monkeypatch):
    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT", str(tmp_path))
    monkeypatch.setattr(reference_search, "env_value", lambda key: "")
    image_url = "https://thumb.wikimedia.org/wikipedia/commons/thumb/photo.jpg/960px-photo.jpg"
    page_url = "https://commons.wikimedia.org/wiki/File:Photo.jpg"
    monkeypatch.setattr(reference_search, "_json", lambda url, params: {"query": {"pages": [{
        "title": "File:Photo.jpg", "imageinfo": [{"thumburl": image_url, "descriptionurl": page_url}],
    }]}})
    data = io.BytesIO()
    Image.new("RGB", (12, 8), "white").save(data, "JPEG")

    def download(url, limit):
        assert url == image_url
        return data.getvalue()

    monkeypatch.setattr(reference_search, "_get", download)
    api = ApiServer()
    status, search = api.route("POST", "/v1/reference-search", {"query": "雨夜站台", "kind": "image"})
    assert status == 200
    assert search["provider"] == "wikimedia"
    assert search["results"][0]["url"] == page_url
    status, selected = api.route("POST", "/v1/reference-search/image", search["results"][0])
    assert status == 201
    reference = frame_path(tmp_path / "_workflow_media", selected["frame"])
    assert reference is not None
    with Image.open(reference) as result:
        assert result.format == "PNG" and result.size == (12, 8)

    for url in ("http://127.0.0.1/image.png", "https://upload.wikimedia.org@localhost/image.png",
                "https://upload.wikimedia.org:8443/image.png", "https://untrusted.example/image.png"):
        status, _ = api.route("POST", "/v1/reference-search/image", {"image": url})
        assert status == 400


def test_brave_web_search_keeps_only_web_links(monkeypatch):
    monkeypatch.setattr(reference_search, "env_value", lambda key: "test-key")

    def search_provider(url, params, **headers):
        assert url.endswith("/web/search")
        assert params["q"] == "民国道具电话"
        assert headers["X-Subscription-Token"] == "test-key"
        return {"web": {"results": [
            {"title": "博物馆藏品", "url": "https://museum.example/phone", "description": "<b>转盘</b>电话"},
            {"title": "无效链接", "url": "javascript:void(0)"},
        ]}}

    monkeypatch.setattr(reference_search, "_json", search_provider)
    assert reference_search.search("民国道具电话", "web") == {"provider": "brave", "results": [
        {"title": "博物馆藏品", "url": "https://museum.example/phone", "image": "", "description": "转盘电话"},
    ]}
