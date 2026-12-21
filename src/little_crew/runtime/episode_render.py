"""Backends, rendering, comparisons and retries."""
from __future__ import annotations

import pathlib
from pathlib import Path
from typing import Any
from typing import Mapping


class RenderStages:
    def _normalize_cloud_image(self, path: Path) -> bytes | None:
        """把**云端产物**统一缩放到引擎分辨率（cover + 中心裁切）。

        ## 为什么必须做（2026-11-13）

        云端生图的输出尺寸由服务商决定：请求 1536x1024，可能返回 1024x1536；
        而 IR 里的 `resolution_matches` 约束与可数审片都按 `engine_resolution`
        （本地 832x480）核对 —— 于是 20 镜全被判 `size-mismatch`、门禁全要返工。

        两种"解法"里选哪个：
        - ❌ 改约束放宽：那等于**删掉合同**，以后真出低分辨率也没人拦
        - ✅ **落盘时归一**：合同不变，输入先被拉齐（本函数）

        返回归一后的字节（供证据链用同一份数据）；不需要归一返回 None。
        """
        be = getattr(self, "backend", None)
        if be is not None and bool(getattr(be, "is_local_by_default", True)):
            return None
        res = getattr(self, "engine_resolution", None)
        if not isinstance(res, (tuple, list)) or len(res) != 2:
            return None
        from little_crew.review.image_review import png_size

        got = png_size(path)
        if got is None or (int(got[0]), int(got[1])) == (int(res[0]), int(res[1])):
            return None
        w, h = int(res[0]), int(res[1])
        tmp = path.with_name(path.stem + "_norm.png")
        vf = (f"scale={w}:{h}:force_original_aspect_ratio=increase,"
              f"crop={w}:{h},setsar=1")
        # ffmpeg 解析：**先看实例属性**（demo 会直接赋绝对路径），再字面量路径，
        # 再环境变量/PATH。2026-11-13：只走 `_ffmpeg()` 时它退化成 "ffmpeg"
        # （本机 PATH 里没有），归一全部 FileNotFoundError —— 而同一集的视频阶段
        # 用的是 `self.ffmpeg` 属性，所以"视频能合、归一失败"。
        exe = "ffmpeg"
        for _cand in (getattr(self, "ffmpeg", None),
                      r"D:\AI\FFmpeg\bin\ffmpeg.exe",
                      str(self._ffmpeg() or "")):
            if _cand and pathlib.Path(str(_cand)).is_file():
                exe = str(_cand)
                break
        try:
            import subprocess as _sp

            _sp.run([exe, "-y", "-hide_banner", "-loglevel", "error",
                     "-i", str(path), "-vf", vf, "-frames:v", "1", str(tmp)],
                    check=True, capture_output=True, timeout=180)
            tmp.replace(path)
            return path.read_bytes()
        except Exception as exc:                              # noqa: BLE001
            print(f"  ⚠️ 云端产物归一失败（保留原尺寸）：{type(exc).__name__}: {exc}")
            return None

    def _run_render_compare(self, picked, irs, per_shot_artifacts) -> None:
        """**同镜对照（B3）**：用同一批 IR 在本地再渲一遍，与云端版并排落盘。

        - 本地版写 `assets/local_shots/<shotId>.png`（不覆盖云端主产物）
        - 报告写 `delivery/render_compare.json`（每镜云端/本地路径、字节、sha256）
        - 拼两张对照图 `delivery/render_compare_1/2.jpg`（每张 6 镜：左云端 / 右本地）
        - **失败不阻断**：对照是证据，不是交付依赖
        """
        if not bool(getattr(self, "compare_local", False)):
            return
        wd = getattr(self, "_workdir", None) or getattr(self, "workdir", None)
        if not wd:
            return
        wd = Path(str(wd))
        print("  ▓ 对照：本地再渲一遍（同一批 IR）…")
        try:
            # ⚠️ `_render` 返回的是 `{"batch": CachedBatch}`（dict），不是 batch 本体；
            # 且对照必须用**本地**渲染器 —— 2026-11-14 第一次跑时主渲染器是云端，
            # 结果 32 张云端图被再渲一遍然后丢弃（¥1.6 白花）。
            # ⚠️ `_Runner.engine_backend()` 读的是 **`self._backend`**（不是 self.backend）。
            # 只换 renderer / self.backend，`_render` 仍会按云端后端分派 —— 2026-11-14 实测 401。
            _saved_r = self.renderer
            _saved_b = getattr(self, "_backend", None)
            _saved_pub = getattr(self, "backend", None)
            _lb = getattr(self, "local_backend", None)
            if getattr(self, "local_renderer", None) is not None:
                self.renderer = self.local_renderer
                if _lb is not None:
                    self._backend = _lb
                    self.backend = _lb
            try:
                _r = self._render(irs)
            finally:
                self.renderer = _saved_r
                if hasattr(self, "_backend"):
                    self._backend = _saved_b
                self.backend = _saved_pub
            batch = _r.get("batch") if isinstance(_r, dict) else _r
            local_dir = wd / "assets" / "local_shots"
            local_dir.mkdir(parents=True, exist_ok=True)
            prefix = f"G-{self.episode_id}-"
            rows = []
            for o in self._outcomes_of(batch):
                gid = str(getattr(o, "graph_id", ""))
                sid = gid[len(prefix):] if gid.startswith(prefix) else gid
                blob = None
                for _n, _b in (getattr(o, "artifacts", {}) or {}).items():
                    if isinstance(_b, (bytes, bytearray)):
                        blob = bytes(_b)
                        break
                local_path = ""
                if getattr(o, "ok", False) and blob:
                    p = local_dir / f"{sid}.png"
                    norm = self._normalize_cloud_image_b64(blob, p)
                    local_path = str(norm or p)
                rows.append({"shotId": sid, "ok": bool(getattr(o, "ok", False)),
                             "local": local_path,
                             "reason": str(getattr(o, "reason", ""))[:120]})
            # 云端版路径：从 per_shot_artifacts 反查 assets/shots/<sid>/
            cloud_root = wd / "assets" / "shots"
            for r in rows:
                hits = list((cloud_root / r["shotId"]).glob("*.png")) \
                    if (cloud_root / r["shotId"]).is_dir() else []
                r["cloud"] = str(hits[0]) if hits else ""
            ok = [r for r in rows if r.get("local") and r.get("cloud")]
            report = {"kind": "render.compare", "mode": "同镜（同一批 IR）",
                      "shots": rows, "compared": len(ok), "total": len(rows),
                      "note": "左云端 / 右本地；本地渲染不参与主流程产物"}
            (_d := wd / "delivery").mkdir(parents=True, exist_ok=True)
            import json as _j
            (_d / "render_compare.json").write_text(
                _j.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            self._render_compare = report
            print(f"  ▓ 对照：{len(ok)}/{len(rows)} 镜两边都有图")
            self._build_compare_sheets(ok, _d)
        except Exception as exc:                              # noqa: BLE001
            print(f"  ⚠️ 同镜对照未完成：{type(exc).__name__}: {exc}")
            self._render_compare = {"kind": "render.compare", "error": str(exc)[:160]}

    def _normalize_cloud_image_b64(self, blob: bytes, path: Path) -> str:
        """把本地渲染的字节写盘（本地尺寸已符合 IR，不归一，只负责落盘）。"""
        try:
            path.write_bytes(blob)
            return str(path)
        except Exception:                                     # noqa: BLE001
            return ""

    def _build_compare_sheets(self, rows: list, out_dir: Path) -> None:
        """每张对照图 6 镜：左列云端、右列本地（ffmpeg xstack）。"""
        try:
            exe = "ffmpeg"
            for _cand in (getattr(self, "ffmpeg", None),
                          r"D:\AI\FFmpeg\bin\ffmpeg.exe",
                          str(self._ffmpeg() or "")):
                if _cand and Path(str(_cand)).is_file():
                    exe = str(_cand)
                    break
            import subprocess as _sp
            W, H = 640, 360
            for sheet_i in range(0, len(rows), 6):
                chunk = rows[sheet_i:sheet_i + 6]
                if not chunk:
                    continue
                cmd = [exe, "-y", "-hide_banner", "-loglevel", "error"]
                for r in chunk:
                    cmd += ["-i", r["cloud"]] if r.get("cloud") else []
                for r in chunk:
                    cmd += ["-i", r["local"]] if r.get("local") else []
                n = len(chunk)
                parts = []
                for i in range(n * 2):
                    parts.append(f"[{i}:v]scale={W}:{H}:force_original_aspect_ratio=decrease,"
                                 f"pad={W}:{H}:(ow-iw)/2:(oh-ih)/2,setsar=1[v{i}]")
                labels = "".join(f"[v{i}]" for i in range(n * 2))
                layout = []
                for i in range(n):
                    layout.append(f"0_{i * H}")          # 云端：左列
                    layout.append(f"{W}_{i * H}")        # 本地：右列
                parts.append(labels + f"xstack=inputs={n * 2}:layout={'|'.join(layout)}")
                out = out_dir / f"render_compare_{sheet_i // 6 + 1}.jpg"
                cmd += ["-filter_complex", ";".join(parts), "-frames:v", "1", str(out)]
                _sp.run(cmd, check=True, capture_output=True, timeout=180)
                print(f"  ▓ 对照图：{out.name}（{n} 镜，左云端/右本地）")
        except Exception as exc:                              # noqa: BLE001
            print(f"  ⚠️ 对照图拼装失败：{type(exc).__name__}: {exc}")

    def _render_cloud(self, picked) -> dict:
        """**整集**走云端图生图：每镜用角色锚点锁脸 + 统一画风（2026-11-14）。

        与 `--render-model`（整集文生图）的区别：
        - `--render-model`：每镜**纯文生图**，人脸靠文字描述，跨镜会漂
        - 本方法：每镜以**锚点图**为参考做 `/images/edits`，同一张脸贯穿全集

        产物按 `G-{episode}-{shotId}` 组织成 `CachedBatch`，与本地渲染的
        下游完全一致（门禁/审片/缓存统计都能接）。
        """
        from concurrent.futures import ThreadPoolExecutor

        from little_crew.runtime.cached_render import CachedBatch, CacheOutcome
        from little_crew.runtime import cloud_render as _cr

        wd = getattr(self, "_workdir", None) or getattr(self, "workdir", None)
        if not wd:
            raise RuntimeError("云端渲染需要 workdir（产物要落盘）")
        wd = Path(str(wd))
        anchors = _cr.load_anchors(wd)
        # 仓库角色库兜底（跨集复用）
        for cid, pth in _cr.load_anchors(Path(__file__).resolve().parents[3]).items():
            anchors.setdefault(cid, pth)
        # 用户显式指定：角色名 -> 锚点（优先于库里按 cid 的匹配）
        for name, pth in (getattr(self, "cast_anchors", None) or {}).items():
            anchors[str(name)] = str(pth)

        style = str(getattr(self, "style_hint", "") or "")
        out_dir = wd / "assets" / "cloud_render"
        rows = [{"shotId": str(getattr(s, "shot_id", "")), "score": 0,
                 "reasons": []} for s in picked]
        print(f"  云端整集：{len(rows)} 镜 · 锚点 {len(anchors)} 个"
              + (f" · 画风「{style}」" if style else ""))
        _cloud_mid = (str(getattr(self, "cloud_model", "") or "")
                      or _cr.DEFAULT_MODEL)
        # A3（2026-11-16）：记下**实际用的云端模型**，交付素材登记才能覆盖它
        self.cloud_model = _cloud_mid
        budget = self._series_budget()
        cloud_options = {"authorize": lambda model: budget.authorize_render("main", model)} if budget else {}
        res = _cr.render_plan(
            picked, rows, anchors, out_dir,
            model=_cloud_mid, extra=style, workers=4, **cloud_options)
        # #6 修复：云端出图尺寸由服务商决定（实测 1672x941），
        # 但 IR 的 resolution_matches 按 engine_resolution(832x480) 校验 ->
        # 落盘前统一归一，否则每镜都会被门禁判 RETRY。
        try:
            for _rec0 in (res.get("records") or ()):
                _p0 = Path(str(_rec0.get("out") or ""))
                if _rec0.get("ok") and _p0.is_file():
                    _n0 = self._normalize_cloud_image(_p0)
                    if isinstance(_n0, (bytes, bytearray)):
                        _p0.write_bytes(bytes(_n0))
        except Exception:
            pass
        from little_crew.runtime.render import FailureKind as _FailureKind

        outcomes: list[CacheOutcome] = []
        prefix = f"G-{self.episode_id}-"
        by_id = {r.get("shotId"): r for r in (res.get("records") or [])}
        for s in picked:
            sid = str(getattr(s, "shot_id", ""))
            rec = by_id.get(sid) or {}
            if rec.get("ok"):
                p = Path(str(rec.get("out") or ""))
                try:
                    blob = p.read_bytes()
                except Exception:                             # noqa: BLE001
                    outcomes.append(CacheOutcome(
                        graph_id=f"{prefix}{sid}", ok=False,
                        failure=_FailureKind.CHANNEL_ERROR,
                        reason=f"产物读不到：{p}"))
                    continue
                _reused = bool(rec.get("reused"))
                try:
                    from little_crew.runtime import shot_manifest as _sm
                    _sm.upsert(wd, shot_id=sid,
                               prompt=str(rec.get("prompt") or ""),
                               model=str(_cloud_mid), anchor=str(rec.get("anchor") or ""),
                               out=str(p), status="ok",
                               cost_cny=(0.0 if _reused else 0.05),
                               meta={"key": str(rec.get("key") or ""),
                                     "reused": _reused})
                except Exception:                            # noqa: BLE001
                    pass
                outcomes.append(CacheOutcome(
                    graph_id=f"{prefix}{sid}", ok=True, from_cache=_reused,
                    # 按 shotId 命名，与本地产物同一套规则（_materialize 会再去重命名）
                    artifacts={f"{sid}.png": blob},
                    seconds=0.0 if _reused else float(rec.get("seconds") or 0.0)))
            else:
                outcomes.append(CacheOutcome(
                    graph_id=f"{prefix}{sid}", ok=False,
                    failure=_FailureKind.JOB_FAILED,
                    reason=str(rec.get("error") or "云端渲染失败")[:160]))
        batch = CachedBatch(outcomes=tuple(outcomes))
        # ---- 费用台账（2026-11-15）：云端调用数/复用数/估算费用 ----
        _new = int(res.get("newCalls") or 0)
        _reused = int(res.get("reused") or 0)
        self._image_calls = {
            "kind": "image.calls", "renderPath": "cloud",
            "cloud": {"attempted": len(rows), "new": _new, "reused": _reused,
                      "unitCny": 0.05,
                      "estCostCny": round(float(res.get("estCostCny") or 0.0), 4)},
            "local": {"new": 0, "reused": 0, "unitCny": 0.0, "estCostCny": 0.0}}
        try:
            import json as _json_ic

            (_ic_dir := wd / "delivery").mkdir(parents=True, exist_ok=True)
            (_ic_dir / "image_calls.json").write_text(
                _json_ic.dumps(self._image_calls, ensure_ascii=False, indent=2),
                encoding="utf-8")
        except Exception:                                     # noqa: BLE001
            pass
        if _reused:
            print(f"  ♻️ 复用已有云端图 {_reused} 张（本次新增 {_new} 张 · "
                  f"估算 ¥{float(res.get('estCostCny') or 0.0):.2f}）")
        else:
            print(f"  云端调用 {_new} 张 · 估算 ¥{float(res.get('estCostCny') or 0.0):.2f}")
        ok_n = len(batch.succeeded)
        print(f"  云端整集：完成 {ok_n}/{len(outcomes)} 镜"
              + (f" · ⚠️ 失败 {len(batch.failed)}" if batch.failed else ""))
        return {"batch": batch}

    def _materialize_batch(self, batch, picked) -> None:
        """把渲染产物**落到 workdir**：`assets/shots/<shotId>/<shotId>-<原文件名>`。

        ## 为什么必须要这一步（2026-11-13 云端整集跑出来的洞）

        本地通道（local-gen / ComfyUI）的产物引用是 URL，缓存层按名字存进
        `cache/t*/` 分片目录，`artifact_resolver` 能按文件名 rglob 找回来。
        但**云端 b64 产物**（`response_b64_path`）是由 HttpChannel 解码后写到
        **系统临时目录**（`%TEMP%/little-crew-inline/...`）的 —— workdir 里没有，
        于是可数审片 32 镜全部 `missing-artifact`、门禁 32 镜全要返工。

        这一步把字节**按镜头写进 workdir**，并把产物名改成稳定且唯一的
        `<shotId>-<basename>`（去掉了 Windows 临时路径里的盘符/反斜杠）。
        """
        wd = getattr(self, "_workdir", None) or getattr(self, "workdir", None)
        if not wd:
            return
        import re as _re

        base = Path(str(wd)) / "assets" / "shots"
        prefix = f"G-{self.episode_id}-"
        for o in self._outcomes_of(batch):
            blobs = getattr(o, "artifacts", None)
            if not isinstance(blobs, dict) or not blobs:
                continue
            gid = str(getattr(o, "graph_id", "") or "")
            sid = gid[len(prefix):] if gid.startswith(prefix) else gid
            clean_map: dict[str, bytes] = {}
            for name, blob in blobs.items():
                if not isinstance(blob, (bytes, bytearray)):
                    continue
                bn = _re.split(r"[\\/]", str(name))[-1]
                if not _re.search(r"\.(png|jpe?g|webp)$", bn, _re.I):
                    bn += ".png"
                nm = f"{sid}-{bn}"
                d = base / sid
                try:
                    d.mkdir(parents=True, exist_ok=True)
                    dst = d / nm
                    dst.write_bytes(bytes(blob))
                except Exception:                             # noqa: BLE001
                    continue
                # 云端产物尺寸由服务商决定 -> 落盘后统一到引擎分辨率
                try:
                    norm = self._normalize_cloud_image(dst)
                except Exception:                             # noqa: BLE001
                    norm = None
                clean_map[nm] = norm if norm is not None else bytes(blob)
            if clean_map:
                try:
                    o.artifacts = clean_map
                except Exception:                             # noqa: BLE001
                    pass

    def _render_backend_healthcheck(self) -> bool:
        """渲染前探一次后端（2026-11-11）。

        EF27 有 6 镜栽在 `channel_unavailable: 无法连接 127.0.0.1:8188`，
        而集成是在**整集跑完 20 分钟后**才发现 —— 6 镜已经永久缺图。
        这里先探一次：不可用就打印一行警告（**不阻断**：可能只是想跑缓存）。
        """
        backend = getattr(self, "backend", None)
        url = str(getattr(backend, "endpoint", "") or "")
        if "8188" not in url:
            return True
        try:
            import urllib.request as _ur

            with _ur.urlopen(url.rstrip("/") + "/system_stats", timeout=5) as r:
                ok = getattr(r, "status", 0) == 200
        except Exception as e:                                # noqa: BLE001
            print(f"  ⚠️ 渲染后端探活失败：{type(e).__name__}: {e}")
            print(f"     （{url}）后面 6 镜级的丢失通常就是它引起的")
            return False
        return bool(ok)

    def _retry_channel_failures(self, batch, irs, rstats):
        """把"通道不可用"的失败镜重试一次（2026-11-11）。

        返回 `(新 batch, 重试成功的镜数)`。只重试瞬时错误
        （`channel_unavailable` / `needs_reconcile`），别的失败不动 ——
        "一律重试"会把模型本身的问题拖成 2 倍时间。
        """
        _retryable = {"channel_unavailable", "needs_reconcile"}
        bad = [o for o in (getattr(batch, "outcomes", ()) or ())
               if not o.ok and (getattr(o.failure, "value", None) or str(getattr(o, "failure", "") or "")) in _retryable]
        if not bad:
            return batch, 0
        _ids = {str(getattr(o, "graph_id", "")) for o in bad}
        _irs = [ir for ir in irs if str(ir.get("graphId") or "") in _ids]
        if not _irs:
            return batch, 0
        try:
            _again = self._render(_irs)
        except Exception as e:                                # noqa: BLE001
            print(f"  ⚠️ 渲染重试未运行：{type(e).__name__}: {e}")
            return batch, 0
        _b2 = (_again or {}).get("batch")
        if _b2 is None:
            return batch, 0
        _fixed = {str(getattr(o, "graph_id", "")) for o in _b2.succeeded}
        # 用重试结果替换原 batch 里同名镜头的结论
        merged = tuple(_b2.succeeded) + tuple(
            o for o in (getattr(batch, "outcomes", ()) or ())
            if str(getattr(o, "graph_id", "")) not in _fixed)
        try:
            from little_crew.runtime.cached_render import CachedBatch

            new_batch = CachedBatch(outcomes=merged)
        except Exception:                                     # noqa: BLE001
            return batch, 0
        return new_batch, len(_fixed)

    def _render(self, irs: list[dict[str, Any]],
                on_progress: Any = None) -> dict[str, Any]:
        """走缓存感知渲染器。

        **引擎差异只在 `render_http_batch` 与 `render_batch` 之间** ——
        缓存、检查点、失败分类全部复用。
        """
        backend = self.engine_backend()
        # 用途守卫（2026-11-13）：主链路渲染**不允许**走"专属某职位"的云端通道
        # （如只给角色设计师用的云端生图）。这里抛错比"悄悄用了"好一万倍。
        try:
            from little_crew.runtime.backend_guard import assert_allowed

            if backend is not None:
                assert_allowed(backend, "render", what="主链路渲染")
        except Exception as _e_bg:                            # noqa: BLE001
            from little_crew.runtime.backend_guard import BackendNotAllowed

            if isinstance(_e_bg, BackendNotAllowed):
                raise
            raise
        # **按后端种类分流**（2026-10-22 修）。
        #
        # 原来只判 `backend is not None` —— 而 ComfyUI 的后端**也非 None**，
        # 于是它被送进 `render_http_batch`（local-gen 的 http 形态），
        # 被 `ComfyChannel` 以「不能提交 http 形态的任务」拒掉。
        #
        # 真编译器、真控制图都准备好了却没生效，卡在这一行判断上。
        from little_crew.models.spec import BackendKind
        kind = getattr(backend, "kind", None) if backend is not None else None
        if backend is not None and kind is not BackendKind.COMFYUI:
            try:
                from little_crew.runtime.render_policy import (
                    explain as _explain_policy,
                    render_workers as _workers_of,
                )

                _w = _workers_of(backend)
                print(f"  {_explain_policy(backend)}")
            except Exception:                                 # noqa: BLE001
                _w = 1
            jobs = [(self._values(ir), ir["graphId"]) for ir in irs]
            if _w > 1 and len(jobs) > 1:
                # 云端才走到这里（本地策略恒为 1）：远端排队，本地只等 I/O
                from little_crew.runtime.render import map_render_jobs

                _outs = map_render_jobs(
                    lambda j: self.renderer.render_http(j[0], backend, job_id=j[1]),
                    jobs, min(_w, len(jobs)))
                # ⚠️ 必须包成 `CachedBatch` 再返回：下游全靠它的派生属性
                # （`cache_hits` / `rendered` / `seconds_saved` …）。
                # 2026-11-13 云端并行首次真跑：直接返回 list -> 成片阶段
                # `AttributeError: 'list' object has no attribute 'cache_hits'`。
                from little_crew.runtime.cached_render import CachedBatch

                return {"batch": CachedBatch(outcomes=tuple(_outs))}
            return {"batch": self.renderer.render_http_batch(jobs, backend)}
        return {"batch": self.renderer.render_batch(irs)}

    def engine_backend(self) -> Any:
        """HTTP 引擎的后端声明；返回 ``None`` 表示走编译路径（ComfyUI）。"""
        return None

    def _values(self, ir: Mapping[str, Any]) -> dict[str, Any]:
        """从 IR 里取出 HTTP 通道需要的入参。

        用**实例上**的步数与种子，而不是写死的常量 ——
        否则调用方改了 `engine_steps` 却不生效，而参数不生效比报错更难发现。

        ⚠️ 2026-11-12：这里**改走 IR 出口编译器**（`compiler/exits.py`）。
        以前是按节点 id 硬取字段（`n_prompt`/`n_neg`/`n_latent`）——
        那等于"HTTP 路径不经过编译"，节点改名或 IR 结构一变就静默取空，
        而且编译器的 notices（控制图/IPAdapter 不被支持）根本传不出来。
        现在：能编译就用编译结果；编译不了退回旧取值并**打印原因**。
        """
        def param(nid: str, key: str) -> Any:
            return next(n for n in ir["nodes"] if n["id"] == nid)["params"][key]

        from little_crew.ir.canonical import content_hash, derive_seed

        sd = (ir.get("provenance") or {}).get("seedDerivation") or {}
        if all(k in sd for k in ("episodeIdx", "sceneIdx", "shotIdx")):
            seed = derive_seed(int(sd.get("projectSeed", self.engine_seed)), int(sd["episodeIdx"]),
                               int(sd["sceneIdx"]), int(sd["shotIdx"]), int(sd.get("attempt", 0)),
                               bits=31)
        else:
            shot_index = int(content_hash(ir).rsplit(":", 1)[-1][:16], 16)
            seed = derive_seed(int(self.engine_seed), 0, 0, shot_index, bits=31)

        def fallback() -> dict[str, Any]:
            return {"prompt": param("n_prompt", "text"),
                    "negative_prompt": param("n_neg", "text"),
                    "width": param("n_latent", "width"),
                    "height": param("n_latent", "height"),
                    "steps": self.engine_steps, "seed": seed}
        try:
            from little_crew.compiler.exits import compile_ir

            out = compile_ir(ir, None, kind="image", seed=seed)
        except Exception as exc:                              # noqa: BLE001
            print(f"  ⚠️ IR 出口编译异常（退回旧取值）：{type(exc).__name__}: {exc}")
            return fallback()
        if not out.ok:
            print(f"  ⚠️ IR 出口编译失败（退回旧取值）：{out.error}")
            return fallback()
        values = {k: out.params[k] for k in
                  ("prompt", "negative_prompt", "width", "height")}
        values["steps"] = self.engine_steps
        values["seed"] = out.params["seed"]
        # notices 只提示一次（一集 40 镜会刷屏）
        for note in out.notices:
            if note not in getattr(self, "_exit_notes_shown", set()):
                self._exit_notes_shown = getattr(self, "_exit_notes_shown", set()) | {note}
                print(f"  ℹ️ IR 出口：{note}")
        return values

    #: 供调用方覆盖的种子（实例级）
    def with_seed(self, seed: int) -> "EpisodeRunner":
        self.engine_seed = int(seed)
        return self
