"""封面设计师自检（2026-11-13）：`review/cover_designer.py`。

锁住六件事：
1 **粗筛**：缺失/过小/非图片被剔除，且按上限**等距抽样**（覆盖整集）
2 **选帧模式**：拼图 -> 一次判断 -> 复制**原分辨率**那张（不是拼图裁片）
3 **"不选"是合法结果**：模型回 pick=0 -> `ok=False`（宁缺毋滥），不随便挑
4 **越界/非法 JSON** -> 不出封面（不静默）
5 **生成模式**：用参考图做图生图；无参考图/无 key -> 明确失败
6 **统一入口** `build_cover(mode=...)` 正确分流
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

_r = []


def check(name, cond, detail=""):
    _r.append((name, bool(cond), detail))


FFMPEG = r"D:\AI\FFmpeg\bin\ffmpeg.exe"


def _mk_image(path: Path, color: str = "gray") -> bool:
    """用 ffmpeg 造一张测试图（项目本身依赖 ffmpeg）。"""
    try:
        subprocess.run([FFMPEG, "-y", "-hide_banner", "-loglevel", "error",
                        # 用 testsrc2（彩色测试图案）—— 纯色图只有 1KB，会被 prefilter 的
                        # min_bytes=8KB 门限剔掉，导致测试自己失败
                        "-f", "lavfi", "-i", f"testsrc2=s=640x360:d=1,format=rgb24",
                        "-frames:v", "1", str(path)], check=True,
                       capture_output=True, timeout=30)
        return path.is_file()
    except Exception:                                         # noqa: BLE001
        return False


class _Client:
    def __init__(self, reply):
        self.reply = reply
        self.calls = 0

    def chat_image(self, *a, **kw):
        self.calls += 1
        return self.reply if isinstance(self.reply, str) else json.dumps(self.reply)


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    print("=" * 66)
    print("封面设计师（cover_designer）—— 自检")
    print("=" * 66)

    from little_crew.review import cover_designer as CD

    print(); print("A. 粗筛与抽样")
    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        ok = []
        for i in range(6):
            p = d / f"s{i}.png"
            if _mk_image(p):
                ok.append((f"S{i}", p))
        imgs = {sid: str(p) for sid, p in ok}
        imgs["S_missing"] = str(d / "nope.png")
        tiny = d / "tiny.png"
        tiny.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 16)
        imgs["S_tiny"] = str(tiny)
        valid, dropped = CD.prefilter(imgs, limit=3)
        check("A1 ★★★ 缺失/过小被剔除",
              {x["shotId"] for x in dropped} >= {"S_missing", "S_tiny"},
              str([x["shotId"] for x in dropped]))
        check("A2 ★★★ 上限生效（limit=3）", len(valid) == 3, str(len(valid)))
        check("A3 ★★★ 等距抽样覆盖首尾（不是只取前 3 个）",
              valid[0][0] == ok[0][0] and valid[-1][0] != ok[2][0], str([s for s, _ in valid]))

        print(); print("B. 拼图与选帧")
        sheet = CD.build_contact_sheet(valid, d / "sheet.jpg")
        check("B1 ★★★ 拼图生成成功且带列/行数",
              sheet.get("ok") and sheet.get("cols") == 2 and sheet.get("count") == 3,
              str(sheet)[:80])
        rep = CD.select_cover({s: str(p) for s, p in ok}, d / "out",
                              client=_Client({"pick": 2, "reason": "主体完整", "bad": []}))
        check("B2 ★★★ 选帧成功并记录 shotId",
              rep.get("ok") and rep.get("shotId") == ok[1][0], str(rep)[:90])
        cover = Path(str(rep.get("cover") or ""))
        check("B3 ★★★ 封面是**原分辨率**那张（不是拼图裁片）",
              cover.is_file() and cover.read_bytes() == ok[1][1].read_bytes(), "")
        check("B4 ★★★ 报告里带 judge 理由与候选清单",
              "主体完整" in str(rep.get("reason")) and len(rep.get("candidates") or []) == 6,
              str(rep.get("candidates"))[:60])

        print(); print("C. 失败语义（宁缺毋滥 / 不静默）")
        rep0 = CD.select_cover({s: str(p) for s, p in ok}, d / "o0",
                               client=_Client({"pick": 0, "reason": "都有硬伤"}))
        check("C1 ★★★ 模型「不选」-> ok=False（不随便挑一张）",
              rep0.get("ok") is False and "不选" in str(rep0.get("error")), str(rep0.get("error")))
        repx = CD.select_cover({s: str(p) for s, p in ok}, d / "o1",
                               client=_Client({"pick": 99}))
        check("C2 ★★★ 越界索引 -> ok=False", repx.get("ok") is False, str(repx.get("error")))
        repb = CD.select_cover({s: str(p) for s, p in ok}, d / "o2",
                               client=_Client("我觉得都不错"))
        check("C3 ★★★ 不给 JSON -> ok=False（不能当已选）",
              repb.get("ok") is False and "JSON" in str(repb.get("error")), str(repb.get("error")))

        print(); print("D. 生成模式")
        empty = CD.generate_cover([], d / "g")
        check("D1 ★★★ 没有参考图 -> 明确失败", empty.get("ok") is False
              and "参考图" in str(empty.get("error")), str(empty.get("error")))

        # 注入假 multipart 响应（避免网络）
        from little_crew import net as _net

        png1x1 = (b"\x89PNG\r\n\x1a\n" + b"0" * 64)
        import base64 as _b64
        fake = json.dumps({"data": [{"b64_json": _b64.b64encode(png1x1).decode()}]}).encode()
        calls = {"n": 0}

        def fake_post(url, fields, files, **kw):
            calls["n"] += 1
            assert url.endswith("/images/edits")
            assert "prompt" in fields and "image" in files
            return fake

        from little_crew.models.image_test_profile import image_test_profile
        with image_test_profile(), \
                patch.object(_net, "post_multipart", fake_post):
            rep_g = CD.generate_cover([ok[0][1]], d / "g2", character="测试角色")
        check("D2 ★★★ 生成模式落盘 cover_generated.png",
              rep_g.get("ok") and Path(str(rep_g.get("out"))).name == "cover_generated.png",
              str(rep_g.get("error")))
        check("D3 ★★★ 走的是 /images/edits 且带 prompt+image",
              calls["n"] == 1 and rep_g.get("bytes") == len(png1x1), str(calls))

        print(); print("E. 统一入口")
        rep_s = CD.build_cover([], {s: str(p) for s, p in ok}, d / "b1", mode="select",
                               client=_Client({"pick": 1}))
        check("E1 ★★ mode=select 走选帧", rep_s.get("mode") == "select", str(rep_s.get("mode")))
        with patch.object(CD, "generate_cover", return_value={"mode": "generate"}) as generate:
            rep_g2 = CD.build_cover([ok[0][1]], {}, d / "b2", mode="generate")
        check("E2 ★★ mode=generate 走生成", rep_g2.get("mode") == "generate",
              str(generate.call_count))

    print(); print("F. 标题（后合成叠字 / 模型画 / 不加）")
    with tempfile.TemporaryDirectory() as td2:
        d2 = Path(td2)
        base = d2 / "base.png"
        _mk_image(base)
        titled = CD.add_title(base, "小剧组 · 第一集", style="classic")
        check("F1 ★★★ 中文字体可发现（跨平台探测）", bool(CD.find_font()), CD.find_font())
        check("F2 ★★★ 叠标题成功且字号按画面自适应",
              titled.get("ok") and int(titled.get("size") or 0) > 0,
              str(titled.get("error")))
        check("F3 ★★★ 叠字后文件确实变了（不是空操作）",
              Path(str(titled.get("out") or "")).is_file()
              and Path(str(titled["out"])).read_bytes() != base.read_bytes(), "")
        long_title = CD.add_title(base, "第一集：那年夏天的最后一个黄昏",
                                  out_path=d2 / "t2.png", style="classic")
        check("F4 ★★ 长标题自动缩小字号",
              long_title.get("ok") and long_title["size"] < titled["size"],
              f"{long_title.get('size')} vs {titled.get('size')}")
        r_none = CD.build_cover([], {"S0": str(base)}, d2 / "n", mode="select",
                                client=_Client({"pick": 1}), title="第一集",
                                title_mode="none")
        check("F5 ★★★ title_mode=none 不叠字",
              r_none.get("titleMode") == "none" and not r_none.get("title"), "")
        r_ov = CD.build_cover([], {"S0": str(base)}, d2 / "o", mode="select",
                              client=_Client({"pick": 1}), title="第一集",
                              title_mode="overlay", title_style="classic")
        check("F6 ★★★ title_mode=overlay 自动叠字并记录",
              isinstance(r_ov.get("title"), dict) and r_ov["title"].get("ok"),
              str(r_ov.get("title"))[:80])

    print(); print("G. 失败不得残留旧封面（2026-11-14 P0）")
    with tempfile.TemporaryDirectory() as td4:
        d4 = Path(td4)
        base = d4 / "base.png"
        _mk_image(base)
        stale = d4 / "cover.png"
        stale.write_bytes(b"OLDCOVER")                  # 上一轮留下的封面
        rep_fail = CD.build_cover([], {"S0": str(base)}, d4, mode="select",
                                  client=_Client("不是 JSON"), title="第一集")
        check("G1 ★★★ 失败时旧 cover.png 被改名为 cover.stale.png",
              not stale.is_file() and (d4 / "cover.stale.png").is_file(),
              str([p.name for p in d4.glob("*")]))
        check("G2 ★★★ 报告里标出 stalePreviousCover（可追溯）",
              bool(rep_fail.get("stalePreviousCover")), str(rep_fail.get("stalePreviousCover")))
        # 成功时：旧的 stale 应被清掉，cover.png 存在
        rep_ok = CD.build_cover([], {"S0": str(base)}, d4, mode="select",
                                client=_Client({"pick": 1}), title="第一集")
        check("G3 ★★★ 成功时清掉 stale、正常出 cover.png",
              rep_ok.get("ok") and (d4 / "cover.png").is_file()
              and not (d4 / "cover.stale.png").is_file(),
              str([p.name for p in d4.glob("*")]))

    print(); print("H. 标题艺术字（2026-11-15：banner 横排 / brush 竖排）")
    with tempfile.TemporaryDirectory() as td5:
        d5 = Path(td5)
        base5 = d5 / "base.png"
        _mk_image(base5)
        rep_b = CD.add_title(base5, "最后一班", out_path=d5 / "b1.png",
                             style="banner", subtitle="THE LAST TRAIN",
                             badge="60 秒短片")
        check("H1 ★★★ banner 样式出图（横排粗体+金描边+缎带）",
              rep_b.get("ok") and rep_b.get("shape") == "poster",
              str(rep_b)[:90])
        check("H2 ★★★ 用的是艺术字体（琥珀/新魏系列，不是雅黑兜底）",
              str(rep_b.get("font") or "").upper().startswith(("STHUPO", "STXINWEI", "STXINGKA", "FZSTK"))
              or "msyh" not in str(rep_b.get("font") or "").lower(),
              str(rep_b.get("font")))
        check("H3 ★★ 副标题与角标写进报告（可追溯）",
              rep_b.get("subtitle") == "THE LAST TRAIN"
              and rep_b.get("badge") == "60 秒短片", str(rep_b.get("badge")))
        # 卡是透明 PNG（rgba）
        card5 = Path(str(rep_b.get("card") or ""))
        pixfmt = ""
        try:
            rr = subprocess.run(
                [CD._ffprobe(), "-v", "error", "-select_streams", "v:0",
                 "-show_entries", "stream=pix_fmt", "-of", "csv=p=0", str(card5)],
                capture_output=True, text=True, check=False)
            pixfmt = (rr.stdout or "").strip().splitlines()[0]
        except Exception:                                     # noqa: BLE001
            pixfmt = ""
        check("H4 ★★★ 标题卡是带 alpha 的透明 PNG", "rgba" in pixfmt, pixfmt)
        rep_v = CD.add_title(base5, "最后一班", out_path=d5 / "v1.png",
                             style="brush", subtitle="THE LAST TRAIN")
        check("H5 ★★★ brush 样式（竖排行楷）出图",
              rep_v.get("ok") and rep_v.get("shape") == "poster", str(rep_v)[:80])
        check("H6 ★★ brush 用行楷字体",
              "STXINGKA" in str(rep_v.get("font") or "").upper()
              or "FZSTK" in str(rep_v.get("font") or "").upper()
              or "STXINWEI" in str(rep_v.get("font") or "").upper(),
              str(rep_v.get("font")))
        rep_c = CD.add_title(base5, "最后一班", out_path=d5 / "c1.png", style="classic")
        check("H7 ★★ classic 仍可回退（不出艺术卡）",
              rep_c.get("ok") and rep_c.get("shape") != "poster", str(rep_c)[:70])
        rep_e = CD.add_title(base5, "   ", out_path=d5 / "e1.png", style="banner")
        check("H8 ★★ 空标题 -> 明确失败（不画空白卡）", rep_e.get("ok") is False, "")

    print(); print("I. 生成式电影海报（模型直接写标题；2026-11-15）")
    with tempfile.TemporaryDirectory() as td6:
        d6 = Path(td6)
        ref6 = d6 / "frame.png"
        _mk_image(ref6)
        calls = {"n": 0, "sizes": [], "prompts": []}

        def _fake_edit(ref, prompt, *, size, out_path):
            calls["n"] += 1
            calls["sizes"].append(size)
            calls["prompts"].append(prompt)
            Path(out_path).write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 64)
            return {"ok": True, "out": str(out_path), "bytes": 72, "seconds": 0.1}

        rep_p = CD.generate_poster(ref6, d6 / "p1", title="最后一班",
                                   subtitle="THE LAST TRAIN", variants=2,
                                   editor=_fake_edit)
        check("I1 ★★★ 生成 2 个变体并落 cover.png",
              rep_p.get("ok") and len(rep_p.get("variants") or []) == 2
              and (d6 / "p1" / "cover.png").is_file(), str(rep_p)[:90])
        check("I2 ★★★ prompt 含标题与「严格保持画风」约束",
              "最后一班" in calls["prompts"][0]
              and "严格保持" in calls["prompts"][0], calls["prompts"][0][:60])
        check("I3 ★★★ 变体是 cine/cine_vertical（不是金色广告风）",
              [v["variant"] for v in rep_p["variants"]] == ["cine", "cine_vertical"],
              str([v["variant"] for v in rep_p["variants"]]))
        check("I4 ★★ 默认 1536x1024（与片子 16:9 一致）",
              calls["sizes"][0] == "1536x1024", str(calls["sizes"]))
        # 第一张失败、第二张成功 -> 仍算成功
        seq = {"i": 0}

        def _flaky(ref, prompt, *, size, out_path):
            seq["i"] += 1
            if seq["i"] == 1:
                raise RuntimeError("模拟失败")
            Path(out_path).write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 64)
            return {"ok": True, "out": str(out_path), "bytes": 72}

        rep_f = CD.generate_poster(ref6, d6 / "p2", title="最后一班",
                                   variants=2, editor=_flaky)
        check("I5 ★★★ 第一张失败不影响整体（变体容错）",
              rep_f.get("ok") and rep_f.get("okVariants") == 1, str(rep_f)[:80])
        rep_all_fail = CD.generate_poster(
            ref6, d6 / "p3", title="最后一班", variants=2,
            editor=lambda *a, **k: {"ok": False, "error": "x"})
        check("I6 ★★★ 全部失败 -> ok=False 且有 error（回退由上层负责）",
              rep_all_fail.get("ok") is False and bool(rep_all_fail.get("error")), "")

    n = sum(1 for _, ok_, _ in _r if ok_)
    print()
    for name, ok_, detail in _r:
        print(f" [{'v' if ok_ else 'X'}] {name}")
        if detail and not ok_:
            print(f"       {detail}")
    print("=" * 66)
    print(f"结果：{n}/{len(_r)} 通过")
    return 0 if n == len(_r) else 1


if __name__ == "__main__":
    raise SystemExit(main())
