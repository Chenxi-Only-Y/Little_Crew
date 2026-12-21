"""关键镜云端渲染（方案 C 的执行层，2026-11-13）。

## 做什么

给一批**已经判定"值得上云端"**的镜头，用现有**角色库锚点图**做图生图（`/images/edits`），
得到"同一角色、更高分辨率与细节"的关键镜，替换掉本地版。

```
镜头描述 + 角色锚点图 -> /images/edits（1536×1024）-> 关键镜新图
```

## 为什么用图生图而不是文生图

"角色用现有库里"—— 库里已有 `assets/characters/<id>/sheet*.png`。
以它为参考图，云端会把**同一张脸**画进新镜头（比纯文字描述稳得多）；
没有锚点的镜头退回文生图。

## 纪律

- **只替换、不删除**：本地版留在原处（可回退、可对比）
- 每镜记录 `{shotId, anchor, model, seconds, out}`，写进渲染记录（由调用方落盘）
- 失败**不阻断**：某镜云端失败就保留本地版，逐条记录
"""

from __future__ import annotations

from little_crew.agent import cancellation

import base64
from contextlib import nullcontext
import json
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Iterable, Mapping

_RENDER_KEY_LOCKS: dict[str, threading.Lock] = {}
_RENDER_LOCKS_GUARD = threading.Lock()


def _key_lock(key: str) -> threading.Lock:
    with _RENDER_LOCKS_GUARD:
        lk = _RENDER_KEY_LOCKS.get(key)
        if lk is None:
            lk = threading.Lock()
            _RENDER_KEY_LOCKS[key] = lk
        return lk


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.tmp.", dir=path.parent)
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        tmp_path.write_bytes(data)
        os.replace(tmp_path, path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def _atomic_write_text(path: Path, text: str) -> None:
    _atomic_write_bytes(path, text.encode("utf-8"))

from little_crew import net
from little_crew.agent.shot_direction import first_frame_prompt
from little_crew.models.http_image import openai_image_backend, openai_image_key

#: 默认云端模型（Sudorelay；2.6 的 edits 可用）
DEFAULT_MODEL = "gpt-image-2.6-sunburst"
#: 默认出图尺寸（与角色设定板一致）
DEFAULT_SIZE = "1536x1024"

#: 关键镜题面模板：**只描述这一镜**，人物身份交给参考图
_PROMPT = (
    "以参考图中的角色为唯一身份基准，绘制一镜漫剧画面（不要改脸型五官/发型/妆容）。"
    "镜头内容：{desc}"
    "{extra}"
    "画风：高精度 3D 半写实国漫 CG，柔和棚光，低饱和；"
    "禁止：改变角色长相、增加未提及的人物、裁切头部、文字水印。"
)


def _anchor_for(characters: Iterable[str], anchors: Mapping[str, str]) -> str:
    """按角色取锚点图。

    ⚠️ 镜头的 `characters` 是**角色名**（如「少女」），而库里目录名是 **character_id**
    （如 `CHAR-A1B2` / `a-heng`）—— 两套都要认，否则永远匹配不上（实测踩到）。
    """
    from little_crew.agent.character_sheet import character_id_for

    for raw in characters or ():
        name = str(raw)
        for key in (name, character_id_for(name)):
            p = str(anchors.get(key) or "")
            if p and Path(p).is_file():
                return p
    return ""


def _prompt_of(shot: Any, extra: str = "") -> str:
    desc = ""
    for key in ("description", "prompt"):
        v = getattr(shot, key, None) if not isinstance(shot, Mapping) else shot.get(key)
        if v:
            desc = str(v)
            break
    original = _PROMPT.replace("{desc}", desc[:600]).replace(
        "{extra}", (f"补充：{extra}。" if extra else ""))
    direction = shot.get("direction") if isinstance(shot, Mapping) else getattr(shot, "direction", None)
    return first_frame_prompt(original, direction)


def content_key(*, prompt: str, anchor: str, model: str, size: str,
                extra: str = "") -> str:
    """内容键：**同一内容重复跑 = 同一个键**（图生图复用的判断依据）。

    含锚点图字节哈希（换锚点 = 换内容，必须重渲），不含 shotId
    （shotId 随集号变，不能用来判断"这张图是不是同一张"）。
    """
    import hashlib as _h

    anchor_sha = ""
    try:
        ap = Path(str(anchor or ""))
        if ap.is_file():
            anchor_sha = _h.sha256(ap.read_bytes()).hexdigest()[:16]
    except Exception:                                         # noqa: BLE001
        anchor_sha = ""
    blob = json.dumps({"model": model, "size": size, "prompt": prompt,
                       "extra": extra, "anchor": anchor_sha},
                      sort_keys=True, ensure_ascii=False)
    return _h.sha256(blob.encode("utf-8")).hexdigest()


def render_one(shot: Any, anchor: str, out_dir: str | Path, *,
               model: str = DEFAULT_MODEL, size: str = DEFAULT_SIZE,
               extra: str = "", authorize=None) -> dict:
    """渲染单个关键镜（图生图；无锚点时退回文生图）。返回记录。**不抛**。"""
    out = Path(str(out_dir))
    out.mkdir(parents=True, exist_ok=True)
    sid = str(getattr(shot, "shot_id", "") if not isinstance(shot, Mapping)
              else shot.get("shot_id") or "shot")
    prompt = _prompt_of(shot, extra)
    ckey = content_key(prompt=prompt, anchor=anchor or "", model=model,
                       size=size, extra=extra)
    dst = out / f"{sid}_cloud.png"
    side = out / f"{sid}_cloud.json"
    with _key_lock(f"{out.resolve()}::{sid}::{ckey}"):
        # ---- 复用（2026-11-15）：同内容已渲过就直接用，**不再计费** ----
        if dst.is_file() and side.is_file():
            try:
                meta = json.loads(side.read_text(encoding="utf-8")) or {}
            except Exception:                                 # noqa: BLE001
                meta = {}
            if str(meta.get("key") or "") == ckey:
                return {"shotId": sid, "ok": True, "out": str(dst),
                        "anchor": anchor or "", "model": model,
                        "prompt": prompt,
                        "seconds": 0.0, "reused": True, "key": ckey}
        t0 = time.time()
        try:
            backend = openai_image_backend(model)
            key = openai_image_key(backend)
            if not key:
                return {"shotId": sid, "ok": False, "error": f"缺少 {backend.api_key_env}"}
            request_model = backend.request_model or model
            with net.request_budget(None) if authorize else nullcontext():
                if anchor and Path(anchor).is_file():
                    data = Path(anchor).read_bytes()
                    ctype = "image/png" if data[:8] == b"\x89PNG\r\n\x1a\n" else "image/jpeg"
                    if cancellation.cancelled():
                        return {"shotId": sid, "ok": False, "cancelled": True, "error": "已取消，未提交"}
                    if authorize:
                        authorize(model)
                    raw = net.post_multipart(
                        f"{backend.endpoint}{backend.path.removesuffix('/generations')}/edits",
                        {"model": request_model, "prompt": prompt, "size": size, "n": "1"},
                        {"image": (f"ref.{ctype.split('/')[-1]}", data)},
                        headers={"Authorization": f"Bearer {key}",
                                 "User-Agent": "OpenAI/Python 1.0"}, timeout=600)
                else:
                    body = json.dumps({"model": request_model, "prompt": prompt,
                                       "size": size, "n": 1}).encode()
                    req = net.urllib.request.Request(
                        f"{backend.endpoint}{backend.path}", data=body,
                        method="POST", headers={"Authorization": f"Bearer {key}",
                                                "Content-Type": "application/json",
                                                "User-Agent": "OpenAI/Python 1.0"})
                    if cancellation.cancelled():
                        return {"shotId": sid, "ok": False, "cancelled": True, "error": "已取消，未提交"}
                    if authorize:
                        authorize(model)
                    with net.urlopen(req, timeout=600) as resp:
                        raw = resp.read()
            obj = json.loads(raw.decode("utf-8", errors="replace"))
            item = (obj.get("data") or [{}])[0]
            img = None
            if item.get("b64_json"):
                img = base64.b64decode(item["b64_json"])
            elif item.get("url"):
                with net.urlopen(net.urllib.request.Request(
                        item["url"], headers={"User-Agent": "OpenAI/Python 1.0"}),
                        timeout=600) as rr:
                    img = rr.read()
            if not img:
                return {"shotId": sid, "ok": False, "error": "响应里没有图片",
                        "seconds": round(time.time() - t0, 1)}
            _atomic_write_bytes(dst, img)
            _atomic_write_text(side, json.dumps(
                {"key": ckey, "shotId": sid, "model": model, "size": size,
                 "anchor": anchor or "", "seconds": round(time.time() - t0, 1),
                 "createdAt": time.time()}, ensure_ascii=False, indent=2))
            return {"shotId": sid, "ok": True, "out": str(dst), "anchor": anchor or "",
                    "model": model, "seconds": round(time.time() - t0, 1),
                    "reused": False, "key": ckey,
                    "bytes": len(img), "usedAnchor": bool(anchor)}
        except Exception as exc:                              # noqa: BLE001
            return {"shotId": sid, "ok": False, "error": f"{type(exc).__name__}: {exc}",
                    "seconds": round(time.time() - t0, 1)}


#: 云端并行度默认值。**云端才并行**：请求在远端排队，本地只是等 I/O；
#: 本地渲染并发实测只快 1.15x（见 render_policy），所以不在这里并行本地。
DEFAULT_WORKERS = 4


def render_plan(shots: Iterable[Any], plan_rows: Iterable[Mapping[str, Any]],
                anchors: Mapping[str, str], out_dir: str | Path, *,
                model: str = DEFAULT_MODEL, extra: str = "",
                workers: int = DEFAULT_WORKERS, authorize=None) -> dict:
    """按计划渲一批关键镜（**云端并行**）。返回 `{ok, rendered, failed, records}`。"""
    from little_crew.runtime.render import map_render_jobs

    by_id = {str(getattr(s, "shot_id", "") if not isinstance(s, Mapping)
                 else s.get("shot_id") or ""): s for s in shots}
    its: list[tuple[str, Any, str, Mapping[str, Any]]] = []
    seen_sids: set[str] = set()
    records: list[dict] = []
    for row in plan_rows:
        sid = str(row.get("shotId") or "")
        if sid in seen_sids:
            continue
        shot = by_id.get(sid)
        if shot is None:
            records.append({"shotId": sid, "ok": False, "error": "找不到该镜"})
            continue
        seen_sids.add(sid)
        chars = getattr(shot, "characters", None) if not isinstance(shot, Mapping) \
            else shot.get("characters")
        its.append((sid, shot, _anchor_for(chars or (), anchors), row))

    def _one(item):
        sid, shot, anchor, row = item
        options = {"authorize": authorize} if authorize is not None else {}
        rec = render_one(shot, anchor, out_dir, model=model, extra=extra, **options)
        rec["score"] = row.get("score")
        rec["reasons"] = row.get("reasons")
        return rec

    if workers > 1 and len(its) > 1:
        records += map_render_jobs(_one, its, min(workers, len(its)))
    else:
        for item in its:
            if cancellation.cancelled():
                break
            records.append(_one(item))
    ok = [r for r in records if r.get("ok")]
    reused = len([r for r in ok if r.get("reused")])
    new_calls = len(ok) - reused
    return {"ok": bool(ok) and not cancellation.cancelled(), "cancelled": cancellation.cancelled(),
            "rendered": len(ok),
            "failed": len(records) - len(ok), "records": records,
            "workers": workers, "reused": reused, "newCalls": new_calls,
            "unitCny": 0.05,
            "estCostCny": round(new_calls * 0.05, 4),
            "seconds": round(sum(float(r.get("seconds") or 0)
                                 for r in records if not r.get("reused")), 1)}


def load_anchors(workdir: str | Path) -> dict[str, str]:
    """从现有角色库读锚点：`assets/characters/<cid>/sheet*.png`。

    **角色就用现有库里的**（用户明确要求）：不重新生成设定图，直接复用。
    优先精修版，其次原版。
    """
    out: dict[str, str] = {}
    base = Path(str(workdir)) / "assets" / "characters"
    if not base.is_dir():
        return out
    for sub in sorted(base.iterdir()):
        if not sub.is_dir():
            continue
        for name in ("sheet_refined.png", "sheet.png", "sheet_refined.jpg", "sheet.jpg"):
            f = sub / name
            if f.is_file():
                out[sub.name] = str(f)
                break
    return out
