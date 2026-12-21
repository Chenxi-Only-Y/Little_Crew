"""One GET at a time. The caller owns URL policy, retries and receipt locking."""
from __future__ import annotations

import hashlib
from http.client import IncompleteRead
import json
from pathlib import Path
import re
from urllib.parse import urlsplit


class TransferFailed(ValueError):
    pass


_OVERLAP = 65536
_ETAG = re.compile(r'"[a-zA-Z0-9._:-]{1,160}"')


def _fingerprint(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


class PartialVideo:
    """Bind a partial to one job and asset. Never persist the signed URL."""

    def __init__(self, path: Path, url: str, limit: int):
        self.path = path
        self.record = path.with_suffix(".resume")
        self.limit = limit
        self.asset = hashlib.sha256(urlsplit(url)._replace(query="").geturl().encode()).hexdigest()
        self.offset = self.total = 0
        self.tag = ""
        if not path.is_file() or not self.record.is_file():
            return
        try:
            state = json.loads(self.record.read_text(encoding="ascii"))
        except ValueError:
            return
        if not isinstance(state, dict) or state.get("asset") != self.asset:
            return
        total, tag = state.get("total"), state.get("etag")
        size = path.stat().st_size
        if (0 < size < limit and (total is None or type(total) is int and size < total <= limit)
                and isinstance(tag, str)
                and (not tag or _ETAG.fullmatch(tag)) and state.get("sha256") == _fingerprint(path)):
            self.offset, self.total, self.tag = size, total, tag

    def headers(self):
        headers = {"Accept-Encoding": "identity"}
        if self.offset:
            if self.tag:
                headers["If-Range"] = self.tag
            headers["Range"] = f"bytes={self.start}-"
        return headers

    @property
    def start(self):
        # Some media hosts have no strong validator. Recheck the seam before appending.
        return self.offset if self.tag else self.offset - min(_OVERLAP, (self.offset + 1) // 2)

    def reject(self):
        self.invalid = True
        self.record.unlink(missing_ok=True)
        raise TransferFailed("88api 视频续传范围或文件版本不一致，请从原任务重新取回")

    def receive(self, response, check):
        previous = self.offset
        headers = getattr(response, "headers", {}) or {}
        if headers.get("Content-Encoding", "identity").lower() != "identity":
            self.reject()
        length = headers.get("Content-Length", getattr(response, "length", None))
        if length is not None:
            if not re.fullmatch(r"[0-9]{1,16}", str(length)):
                self.reject()
            length = int(length)
        tag = headers.get("ETag", "")
        tag = tag if _ETAG.fullmatch(tag) else ""
        status = getattr(response, "status", 200)
        if status == 206:
            match = re.fullmatch(r"bytes (\d{1,16})-(\d{1,16})/(\d{1,16})", headers.get("Content-Range", ""))
            if not match:
                self.reject()
            start, end, total = map(int, match.groups())
            if (start != self.start or not start <= end < total
                    or length is not None and length != end - start + 1
                    or self.offset and (total <= self.offset or self.total is not None and total != self.total
                                        or self.tag and headers.get("ETag") and tag != self.tag)):
                self.reject()
            tag = self.tag or tag
        elif status == 200 and not headers.get("Content-Range"):
            # Ignored Range or If-Range mismatch. A full response must replace, never append.
            self.offset, total = 0, length
            end = total - 1 if total is not None else self.limit - 1
        else:
            self.reject()
        if total is not None and total > self.limit:
            raise ValueError("88api 返回的视频超过工作台下载上限")
        # If a host ignores Range and then drops the full transfer as well,
        # keep the longer verified prefix for the next attempt.
        target = self.path.with_suffix(".incoming") if previous and not self.offset else self.path
        try:
            self._write(response, check, target, previous, end, total, tag)
            if target != self.path:
                target.replace(self.path)
            self.record.unlink(missing_ok=True)
        finally:
            if target != self.path:
                target.unlink(missing_ok=True)

    def _write(self, response, check, target, previous, end, total, tag):
        size = self.start
        partial = self.offset
        try:
            with target.open("r+b" if partial else "wb") as out:
                out.seek(size)
                while True:
                    check()
                    try:
                        block = response.read(65536)
                    except IncompleteRead as exc:
                        block = exc.partial
                        if not block:
                            raise
                        interrupted = exc
                    else:
                        interrupted = None
                    if not block:
                        break
                    if size + len(block) > end + 1:
                        self.reject()
                    if size < partial:
                        n = min(partial - size, len(block))
                        if out.read(n) != block[:n]:
                            self.reject()
                        block = block[n:]
                        size += n
                    out.write(block)
                    size += len(block)
                    if interrupted:
                        raise interrupted
            if not size or total is not None and size != total:
                raise TransferFailed("88api 下载视频传输失败（视频文件未完整接收）")
        except Exception:
            if not getattr(self, "invalid", False) and previous < size < (total or self.limit):
                if target != self.path:
                    target.replace(self.path)
                state = dict(asset=self.asset, total=total, etag=tag, sha256=_fingerprint(self.path))
                temp = self.record.with_suffix(".tmp")
                temp.write_text(json.dumps(state), encoding="ascii")
                temp.replace(self.record)
            raise
