"""配音轨自检：抽台词 · 挂镜头 · 合成+对齐（用假后端，不跑真 TTS）。"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

from little_crew.runtime.voice_track import (
    assign_to_shots, build, parse_dialogue, synth_with_pauses,
)

_r = []


def check(name, cond, detail=""):
    _r.append((name, bool(cond), detail))


class _Shot:
    def __init__(self, sid, scene, secs):
        self.shot_id, self.scene_id, self.duration_sec = sid, scene, secs


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    print("=" * 66)
    print("配音轨（抽台词 -> 挂镜头 -> 合成对齐）—— 自检")
    print("=" * 66)

    print(); print("A. 抽台词")
    t = '汤溅出来「别碰」。少女：「我不去。」\n父亲：你走吧。\n母亲说道：“别去了。”'
    bare = parse_dialogue(t)
    check("A1 ★★ 没白名单时会误抽动作（这是已知弱点）",
          len(bare) > 2, str([x["character"] for x in bare]))
    guarded = parse_dialogue(t, known={"少女", "父亲", "母亲"})
    names = [x["character"] for x in guarded]
    check("A2 ★★★ 给白名单只认真人名", set(names) == {"少女", "父亲", "母亲"}, str(names))
    check("A3 ★★ 名字后的「说道」被削掉", "母亲" in names and "母亲说道" not in names, str(names))
    check("A4 ★ 三种引号都认（「」“”\"\"）",
          len(parse_dialogue('甲：「一」乙：“二”', known={"甲", "乙"})) == 2, "")
    check("A5 ★★ 内景/字幕这类前缀不被当成人名",
          parse_dialogue("内景：「夜」", known=None) == [], "")
    check("A6 空文本返回空", parse_dialogue("") == [], "")

    print(); print("B. 挂到镜头上")
    shots = [_Shot("SH1", "S01", 5.0), _Shot("SH2", "S01", 6.0),
             _Shot("SH3", "S02", 8.0)]
    lines = [{"character": "甲", "text": "一", "sceneId": "S01"},
             {"character": "甲", "text": "二", "sceneId": "S01"},
             {"character": "乙", "text": "三", "sceneId": "S09"}]
    rows, dropped = assign_to_shots(lines, shots)
    check("B1 ★★ 同场两句挂到该场第 1、2 镜",
          [r["shotId"] for r in rows] == ["SH1", "SH2"], str([r["shotId"] for r in rows]))
    check("B2 ★★★ 挂不上的台词进 dropped（不许悄悄消失）",
          len(dropped) == 1 and dropped[0]["reason"] == "该场没有镜头", str(dropped))
    check("B3 ★ 镜头时长被带过来", rows[0]["shotSeconds"] == 5.0, "")

    print(); print("C. 合成 + 对齐（假后端）")
    def write_wav(path, seconds):
        import wave

        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with wave.open(str(path), "wb") as stream:
            stream.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
            stream.writeframes(b"\0\0" * (8000 * seconds))

    def fake_synth(text, path, voice="", instruction=""):
        write_wav(path, 7)
        return {"ok": True, "seconds": 7.0, "voice": voice,
                "instruction": instruction, "error": "", "sha256": "abc"}

    with tempfile.TemporaryDirectory() as td:
        rep = build([{"character": "甲", "text": "一", "sceneId": "S01"},
                     {"character": "乙", "text": "二", "sceneId": "S02"}],
                    shots, synth=fake_synth,
                    cast_map={"甲": {"voice": "", "instruction": "甲声"},
                              "乙": {"voice": "", "instruction": "乙声"}},
                    out_dir=td)
        check("C1 ★★ 两句都合成成功", len(rep["utterances"]) == 2, str(len(rep["utterances"])))
        check("C2 ★★ 音频 7s vs 镜头 5s -> 拉长镜头",
              rep["utterances"][0]["align"]["action"] == "extend",
              str(rep["utterances"][0]["align"]))
        check("C3 ★★★ 指标算出来了（对齐/一致性/失败率）",
              rep["report"]["total"] == 2 and "align" in rep["report"], "")
        check("C4 ★★★ 明确写出「没做什么」",
              any("混流" in x for x in rep["notDone"]), str(rep["notDone"])[:40])

    print(); print("D. 失败自愈（真跑 EF14 踩到：1/33 句瞬时失败）")
    def flaky_synth(text, path, voice="", instruction=""):
        """第一次失败、第二次成功 —— 模拟 TTS 瞬时错误。"""
        key = str(text)
        if key not in _seen:
            _seen.add(key)
            return {"ok": False, "seconds": 0.0, "error": "FileNotFoundError: 假故障"}
        write_wav(path, 4)
        return {"ok": True, "seconds": 4.0, "voice": voice,
                "instruction": instruction, "error": "", "sha256": "def"}

    _seen = set()
    with tempfile.TemporaryDirectory() as td:
        rep2 = build([{"character": "甲", "text": "别碰我", "sceneId": "S01"}],
                     shots, synth=flaky_synth,
                     cast_map={"甲": {"voice": "", "instruction": "甲声"}},
                     out_dir=td)
        u = rep2["utterances"][0]
        check("D1 ★★★ 瞬时失败会重试，最终成功", bool(u["ok"]), str(u)[:90])
        check("D2 ★★ 重试次数被记录（retried）", int(u.get("retried") or 0) >= 2,
              str(u.get("retried")))
        check("D3 ★★ 失败率指标为 0（自愈后不算失败）",
              float(rep2["report"].get("failRate") or 0) == 0.0,
              str(rep2["report"].get("failRate")))


    print(); print("H. 目录不存在时也要能写（2026-11-11 真因）")
    with tempfile.TemporaryDirectory() as td2:
        deep = Path(td2) / "voice" / "nested" / "v.wav"   # 父目录不存在
        def _fake_ok(text, path, voice="", instruction=""):
            # 必须写**合法 wav**：join_wavs 用 wave 读段，假字节会报 "not a WAVE file"
            import wave as _w

            Path(str(path)).parent.mkdir(parents=True, exist_ok=True)
            with _w.open(str(path), "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(24000)
                w.writeframes(b"\x00\x00" * 4800)
            return {"ok": True, "seconds": 0.2, "voice": voice,
                    "instruction": instruction, "error": "", "sha256": "h"}
        r = synth_with_pauses("喂，你醒着吗？你的腿……", str(deep),
                              synth=_fake_ok, max_seconds=6.0)
        check("H1 ★★★ 多段合成会自动建父目录（原来必 FileNotFound）",
              bool(r.get("ok")) and deep.is_file(),
              f"ok={r.get('ok')} err={str(r.get('error'))[:80]}")

    print(); print("I. 走 IR 音频出口（2026-11-12）")
    with tempfile.TemporaryDirectory() as td3:
        rep = build([{"character": "少女", "text": "喂，你醒着吗？", "sceneId": "S01",
                      "shotSeconds": 6.0}], [_Shot("SH9", "S01", 6.0)],
                    synth=fake_synth, cast_map={"少女": {"voice": "girl"}},
                    out_dir=str(td3))
        u = rep["utterances"][0]
        check("I1 ★★★ 配音行带 exitHash（进得了证据链）",
              bool(u.get("exitHash")), str(u.get("exitHash"))[:24])
        check("I2 ★★ 音色仍来自 cast_map（编译没改语义）", u.get("voice") == "girl",
              u.get("voice"))

    n = sum(1 for _, ok, _ in _r if ok)
    print()
    for name, ok, detail in _r:
        print(f" [{'v' if ok else 'X'}] {name}")
        if detail and not ok:
            print(f"       {detail}")
    print("=" * 66)
    print(f"结果：{n}/{len(_r)} 通过")
    return 0 if n == len(_r) else 1


if __name__ == "__main__":
    raise SystemExit(main())
