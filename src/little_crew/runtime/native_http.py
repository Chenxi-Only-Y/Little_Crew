"""Credential-scoped transport for native model APIs and untrusted media links."""
from __future__ import annotations

import base64
import hmac
import json
import mimetypes
import re
import time
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request
from uuid import uuid4

from little_crew import net
from little_crew.runtime import probe_http
from little_crew.runtime.model_gateway import checkpoint


class Rejected(ValueError):
    """Explicit rejection before the provider accepted a job."""


def _jwt(pair):
    if ":" not in pair:
        return pair
    access, secret = pair.split(":", 1)
    if not access or not secret:
        raise ValueError("可灵需要有效的 AccessKey:SecretKey 或 JWT")
    def b64(data):
        return base64.urlsafe_b64encode(data).rstrip(b"=")
    now = int(time.time())
    token = b64(b'{"alg":"HS256","typ":"JWT"}') + b"." + b64(json.dumps(
        dict(iss=access, nbf=now-5, exp=now+1800)).encode())
    return (token + b"." + b64(hmac.digest(secret.encode(), token, "sha256"))).decode()


def auth(wire, key):
    if not key or "\n" in key or "\r" in key:
        raise ValueError("请在设置中配置有效的供应商密钥")
    field = {"google.native": "x-goog-api-key", "imagen.native": "x-goog-api-key",
             "azure-speech.native": "Ocp-Apim-Subscription-Key", "volc-tts.native": "X-Api-Key", "elevenlabs.native": "xi-api-key",
             "bfl.native": "x-key", "ideogram.native": "Api-Key"}.get(wire)
    if field:
        return {field: key}
    if wire == "kling.native":
        key = _jwt(key)
    prefix = {"vidu.native": "Token ", "fal.native": "Key "}.get(wire, "Bearer ")
    headers = {"Authorization": prefix + key}
    if wire == "runway.native":
        headers["X-Runway-Version"] = "2024-11-06"
    return headers


def multipart(fields, files=()):
    boundary = "lc" + uuid4().hex
    chunks = []
    for name, value in fields.items():
        chunks.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())
    for field, path in files:
        mime = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
        chunks.extend((f'--{boundary}\r\nContent-Disposition: form-data; name="{field}"; filename="input{path.suffix}"\r\nContent-Type: {mime}\r\n\r\n'.encode(),
                       path.read_bytes(), b"\r\n"))
    chunks.append(f"--{boundary}--\r\n".encode())
    return b"".join(chunks), {"Content-Type": "multipart/form-data; boundary=" + boundary}


def transfer(url, headers=None, body=None, *, limit=64 * 1024**2, destination=None, timeout=120, redirects=2):
    checkpoint()
    parts = urlsplit(url)
    if (parts.scheme != "https" or not parts.hostname or parts.username is not None or parts.fragment
            or "\\" in url or any(ord(c) < 32 for c in url)):
        raise ValueError("原生通道只接受安全的 HTTPS 地址")
    fields = dict(headers or {})
    if isinstance(body, dict):
        body = json.dumps(body, allow_nan=False, ensure_ascii=False).encode()
        fields["Content-Type"] = "application/json"
    request = Request(url, data=body, headers=fields)
    net.authorize_request(request)
    try:
        with probe_http.opener(public_only=True).open(request, timeout=timeout) as response:
            from contextlib import nullcontext
            from io import BytesIO
            total = 0
            with (destination.open("wb") if destination else nullcontext(BytesIO())) as output:
                while chunk := response.read(256 * 1024):
                    checkpoint()
                    total += len(chunk)
                    if total > limit:
                        raise ValueError("供应商响应超出接收上限")
                    output.write(chunk)
                length = response.headers.get("Content-Length", "")
                if length.isdecimal() and total != int(length):
                    raise ValueError("供应商返回的文件不完整")
                return None if destination else output.getvalue()
    except HTTPError as exc:
        location = exc.headers.get("Location") if exc.headers else None
        exc.close()
        if destination and body is None and redirects and exc.code in (301, 302, 303, 307, 308) and location:
            from urllib.parse import urljoin
            # Signed CDN redirect. Never forward authentication or accept non-public addresses.
            return transfer(urljoin(url, location), limit=limit, destination=destination, timeout=timeout, redirects=redirects-1)
        kind = Rejected if exc.code in (400, 401, 403, 404, 405, 413, 415, 422, 429) else ValueError
        raise kind(f"供应商返回 HTTP {exc.code}，请核对服务地域、授权和请求参数") from None
    except OSError:
        raise ValueError("供应商连接中断，若已提交请先核对任务记录") from None


def call(url, headers, body=None):
    try:
        obj = json.loads(transfer(url, headers, body))
    except (UnicodeError, json.JSONDecodeError):
        raise ValueError("供应商未返回可解析的 JSON") from None
    if not isinstance(obj, dict) or obj.get("error"):
        raise ValueError("服务端没有返回有效任务结果")
    if (obj.get("base_resp") or {}).get("status_code", 0) not in (0, "0"):
        raise Rejected("MiniMax 拒绝了请求，请核对模型、额度和参数")
    return obj


def data_uri(path, limit=16 * 1024**2):
    if not 0 < path.stat().st_size <= limit:
        raise ValueError(f"该通道的单份内联素材需在 {limit // 1024**2} MB 以内")
    mime = mimetypes.guess_type(str(path))[0]
    if not mime or not mime.startswith(("image/", "video/", "audio/")):
        raise ValueError("素材格式无效")
    return "data:" + mime + ";base64," + base64.b64encode(path.read_bytes()).decode()


def oss(base, headers, model, path):
    """Request a short-lived policy. No account header goes to the object store."""
    ticket = call(base + "/uploads?" + urlencode({"action": "getPolicy", "model": model}), headers)
    policy = ticket.get("data", {})
    host = policy.get("upload_host", "")
    if not re.fullmatch(r"https://[a-zA-Z0-9.-]+\.aliyuncs\.com/?", host):
        raise ValueError("百炼未返回有效的 OSS 上传地址")
    object_key = f"{policy['upload_dir']}/{uuid4().hex}{path.suffix}"
    fields = {"OSSAccessKeyId": policy["oss_access_key_id"], "Signature": policy["signature"],
              "policy": policy["policy"], "key": object_key, "success_action_status": "200",
              "x-oss-object-acl": policy["x_oss_object_acl"],
              "x-oss-forbid-overwrite": policy["x_oss_forbid_overwrite"]}
    body, metadata = multipart(fields, [("file", path)])
    transfer(host, metadata, body, limit=65536)
    return "oss://" + object_key


def wait(seconds=3):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        checkpoint()
        time.sleep(max(0, min(.25, end-time.monotonic())))


def token(value):
    if not isinstance(value, (str, int)) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,192}", str(value)):
        raise ValueError("供应商任务编号无法识别，请核对原任务")
    return str(value)
