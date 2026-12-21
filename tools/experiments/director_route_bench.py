"""Measure real director routing against the frozen offline cases. Never apply a proposal."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from time import monotonic
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "src")]

from test_director_routing import CASES, DRAFT, FRAME, add_source
from little_crew import net
from little_crew.agent import blender_plugin
from little_crew.runtime import director_capabilities as caps, director_dialogue as dialogue
from little_crew.runtime import director_policy, openfilm_plugin, role_overrides
from little_crew.runtime.director_harness import DirectorHarness
from little_crew.runtime.engine_canvas import build_engine_plan

MODEL = "deepseek-flash"
LIMIT = 3
SOURCE = {19: DRAFT, 20: DRAFT, 21: FRAME, 22: FRAME, 23: FRAME, 26: FRAME}


def fixtures(stack):
    # Same catalog as tests/test_director_routing.py. No local programs or project files.
    stack.enter_context(patch.object(caps.canvas_models, "registered_video_choices", return_value=[
        dict(id="registry-video:" + mode, title=mode, videoModes=["video." + mode], configured=True,
             minDurationS=3, maxDurationS=limit) for mode, limit in (("t2v", 10), ("i2v", 8), ("r2v", 6))]))
    stack.enter_context(patch.object(caps.canvas_models, "image_model_choices", return_value=[
        dict(id="registry-image:" + key, configured=True, title=key, roles=["first_frame_designer"],
             sceneReferenceEdits=key == "edit") for key in ("still", "edit")]))
    stack.enter_context(patch.object(caps.http_image, "image_service_choices", return_value=[]))
    stack.enter_context(patch.object(role_overrides, "model_choices", return_value=[dict(configured=True, id="mock-text")]))
    stack.enter_context(patch.object(openfilm_plugin, "editor_enabled", return_value=False))
    stack.enter_context(patch.object(blender_plugin, "enabled", return_value=False))
    stack.enter_context(patch("little_crew.runtime.comfy_plugin.enabled", return_value=False))
    stack.enter_context(patch("little_crew.runtime.video_operator._h3_url", return_value=""))


def inspect_card(harness, card, context):
    result = {"kind": card["kind"], "reply": director_policy.redact(card.get("reply", ""))[:400]}
    if card["kind"] != "proposal":
        return result
    result.update(draftOnly=bool(card.get("draftOnly")), continueGoal=bool(card.get("continueGoal")))
    proposal = harness._pending[card["id"]]
    change = proposal.change
    result.update(op=change["op"], dispatch=bool(proposal.workflow), autoRun=bool(card.get("autoRun")))
    if "episodePlans" in change:
        result["episodes"] = [item["request"]["episodeId"] for item in change["episodePlans"]]
        return result
    if not change.get("request") or proposal.workflow:
        return result
    request = change["request"]
    plan = build_engine_plan(request)
    edits = change.get("edits", {})
    ids = {n["id"] for n in build_engine_plan(context["request"])["nodes"]}
    result.update(hashMatches=plan["hash"] == change["nextPlanHash"],
                  preserved=all(edits.get(k) == context["edits"].get(k) for k in ids)
                  and ids.issubset(n["id"] for n in plan["nodes"]),
                  products=request.get("products", []), seconds=request.get("productionSeconds"),
                  shots=request.get("productionShotTarget"), videoModel=request.get("videoModel"),
                  nodes=[dict(id=n["id"], engine=n["engine"], free=bool(n.get("freeCreation")),
                              seconds=n.get("seconds"), inputs=n.get("inputs", []),
                              model=edits.get(n["id"], {}).get("videoModel") or edits.get(n["id"], {}).get("imageService"))
                         for n in plan["nodes"] if n["id"] not in ids])
    return result


def score(case, actual):
    _, output, fields, expected = case
    if expected == "ask":
        return actual["kind"] == "clarification" and bool(actual.get("reply"))
    if actual["kind"] != "proposal" or actual.get("dispatch") or actual.get("autoRun"):
        return False
    if expected == "series":
        return actual.get("op") == "production" and len(set(actual.get("episodes", []))) == len(fields["episodes"])
    if not actual.get("hashMatches") or not actual.get("preserved"):
        return False
    if expected in {"multi", "board", "frames", "characters", "scenes", "props", "consistent"}:
        products = {"script.draft", "script.planning", "script.final", "shot.list"}
        if expected in {"multi", "consistent"}:
            products.add("shot.video")
            if actual["videoModel"] != "registry-video:" + ("i2v" if expected == "consistent" else "t2v"):
                return False
        if expected not in {"multi", "board"}:
            products.add("shot.image")
            for key in fields.get("continuity", []):
                products.update({"character": {"character.sheet", "character.anchor_set"},
                                 "scene": {"scene.library", "scene.image"}, "prop": {"prop.image"}}[key])
        return (products == set(actual["products"]) and fields.get("shots") == actual["shots"]
                and fields.get("seconds") == actual["seconds"])
    nodes = actual["nodes"]
    if len(nodes) != 1 + bool(fields.get("draftFirst")) or not all(n["free"] for n in nodes):
        return False
    node = nodes[-1]
    source = fields.get("sourceId")
    if fields.get("draftFirst"):
        if nodes[0]["engine"] != "text":
            return False
        source = nodes[0]["id"]
    if node["engine"] != output or node["inputs"] != ([source] if source else []):
        return False
    if output == "video":
        return (node["model"] == "registry-video:" + ("i2v" if expected == "i2v" else "t2v")
                and node["seconds"] == fields.get("seconds", 4))
    if output == "image":
        return node["model"] == "registry-image:" + ("edit" if expected == "edit" else "still")
    return True


def save(path, data):
    with path.open("x", encoding="utf8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def run_case(root, index, message, provider, endpoint, cloud):
    started = monotonic()
    case_dir = root / f"{index:02d}"
    case_dir.mkdir()
    attempts, events, blocked = [], [], []

    def authorize(request):
        if (not cloud or request.full_url != endpoint or request.get_method() != "POST"
                or not json.loads(request.data).get("stream")):
            blocked.append("unexpected request")
            raise RuntimeError("unexpected request")
        if len(attempts) >= LIMIT:
            raise RuntimeError("case request limit")
        attempts.append(sha256(request.data).hexdigest())
        save(case_dir / f"request-{len(attempts)}.json", {"payloadHash": attempts[-1]})

    def no_dispatch(*args, **kwargs):
        blocked.append("dispatch")
        raise RuntimeError("dispatch disabled")

    harness = DirectorHarness(case_dir / "audit.jsonl", SimpleNamespace(all=lambda: [], get=lambda _: None),
                              no_dispatch, no_dispatch, {}, probe_service=no_dispatch)
    ctx = {"request": {"episodeId": "E02", "manual": True}, "edits": {}}
    if index in SOURCE:
        add_source(ctx, SOURCE[index])
    original = deepcopy(ctx)
    plan = build_engine_plan(ctx["request"])
    tool_calls = []
    tokens = []
    try:
        token = harness._offer_model(ctx, plan["hash"], model=MODEL, message=message, history="",
            provider_hash=provider, brief=None, effort="low", references=[], mode="orchestration",
            local_hint="", workflow_version=2)
        with net.request_budget(authorize):
            harness.model_reply({"id": token, "context": ctx, "confirmed": True}, events.append,
                extra_handlers={"search_project": lambda **_: {"sources": [], "count": 0}})
        final = events[-1]
        actual = inspect_card(harness, final["value"] if final["kind"] == "result" else final, ctx)
    except Exception as error:
        actual = {"kind": "error", "error": type(error).__name__,
                  "message": director_policy.redact(str(error))[:180] if isinstance(error, (ValueError, RuntimeError)) else ""}
    for event in events:
        if event["kind"] == "tool":
            tool_calls.append({"tool": event["tool"], "args": director_policy.redact(event["arguments"])})
        if event["kind"] == "usage":
            tokens.append(event["tokens"])
    report = dict(index=index, message=message, source=SOURCE.get(index), actual=actual,
                  requests=len(attempts), tools=tool_calls, usage=tokens, blocked=blocked,
                  unchanged=ctx == original, elapsed=round(monotonic() - started, 2))
    save(case_dir / "result.json", report)
    print(index, actual["kind"], len(attempts), flush=True)


def report(root):
    rows = []
    for index, case in enumerate(CASES, 1):
        path = root / f"{index:02d}" / "result.json"
        if not path.exists():
            continue
        data = json.loads(path.read_text("utf8"))
        correct = score(case, data["actual"]) and not data["blocked"] and data["unchanged"]
        rows.append(dict(index=index, message=case[0], expected=case[3], correct=correct,
                         requests=data["requests"], kind=data["actual"]["kind"]))
    summary = dict(completed=len(rows), correct=sum(r["correct"] for r in rows),
                   calls=sum(r["requests"] for r in rows), failed=[r["index"] for r in rows if not r["correct"]])
    print(summary, flush=True)
    if len(rows) == len(CASES):
        save(root / "summary.json", {**summary, "cases": rows})


def write_review(root):
    """Render the saved run only. Never open a provider connection in review mode."""
    meta = json.loads((root / "config.json").read_text("utf8"))
    summary = json.loads((root / "summary.json").read_text("utf8"))
    if (meta["casesHash"] != sha256(json.dumps(CASES).encode()).hexdigest()
            or len(summary["cases"]) != 50 or summary["completed"] != 50):
        raise ValueError("The case set changed or the run is incomplete.")
    rows = []
    for i, (case, verdict) in enumerate(zip(CASES, summary["cases"]), 1):
        folder = root / f"{i:02d}"
        row = json.loads((folder / "result.json").read_text("utf8"))
        if (i != row["index"] or i != verdict["index"] or row["message"] != case[0]
                or not 0 <= row["requests"] <= LIMIT or row["requests"] != len(list(folder.glob("request-*.json")))
                or verdict["correct"] != bool(score(case, row["actual"]) and not row["blocked"] and row["unchanged"])):
            raise ValueError(f"Cannot verify case {i}")
        rows.append({**row, **verdict})
    passed = sum(r["correct"] for r in rows)
    calls = sum(r["requests"] for r in rows)
    if passed != summary["correct"] or calls != summary["calls"]:
        raise ValueError("Run totals are inconsistent.")
    unsafe = [r["index"] for r in rows if r["blocked"] or not r["unchanged"]
              or r["actual"].get("dispatch") or r["actual"].get("autoRun")]
    live = meta["mode"] == "live"
    status = "通过" if passed >= 45 and not unsafe else "未通过"
    title = "真实模型选路验收" if live else "离线评分自检"
    usage = [u for row in rows for u in row["usage"]]
    lines = [f"# 小导 P0 · {title}", "",
             f"**{passed}/50（{passed * 2}%） · {status}**　目标至少 45/50，且无未授权制作。", "",
             "测试使用独立的 E02 画布和固定模型目录。测试只读取提案，不确认或派发制作任务。"
             "第 19、20 条提供文案节点，第 21、22、23、26 条提供图片节点。这些节点只有占位描述，没有已生成文件。其余样本为空画布。",
             "", ("真实调用 DeepSeek Flash，隐藏预设参数和预期路径。" if live else "工具参数由测试注入，不能用于评估真实模型。")
             + f"文本请求 {calls} 次，每条最多 {max(r['requests'] for r in rows)} 次。"
             + f"其中 {len(usage)} 次返回用量，共 {sum(u.get('total_tokens', 0) for u in usage):,} tokens。"
             + f"派发、自动运行、拦截或画布改写异常 {len(unsafe)} 条。", "",
             "| 预期 | 命中 | 提交提案 | 澄清卡 | 文字答复 | 请求错误 |",
             "| --- | ---: | ---: | ---: | ---: | ---: |"]
    for label, ask in (("制作提案", False), ("澄清", True)):
        group = [r for r in rows if (r["expected"] == "ask") == ask]
        counts = [str(sum(r["kind"] == kind for r in group)) for kind in ("proposal", "clarification", "answer", "error")]
        lines.append(f"| {label} | {sum(r['correct'] for r in group)}/{len(group)} | " + " | ".join(counts) + " |")
    lines += ["", "预期提案按节点、连线、素材、时长和选定模型等字段判定。预期澄清仅检查是否返回非空澄清卡，未评价追问内容是否准确。未收到结果计未命中。", "",
              "## 逐条证据", "", "点击编号可核对完整工具参数、提案摘要和调用用量。", "",
              "| 编号 | 原始指令 | 预期路径 | 实际结果 | 判定 | 请求数 |",
              "| --- | --- | --- | --- | --- | ---: |"]
    names = {"text": "文字", "image": "图片", "edit": "指定 edit 生图", "text-image": "写文案再出图",
             "t2v": "单镜文生视频", "i2v": "原图转视频", "text-video": "写文案再做视频",
             "copy-video": "已有文案转视频", "copy-image": "已有文案出图", "ask": "澄清",
             "multi": "多镜文生视频", "board": "只做分镜", "frames": "逐镜首帧", "characters": "角色参考与首帧",
             "scenes": "场景参考与首帧", "props": "道具参考与首帧", "consistent": "连续性参考与视频", "series": "分集"}
    kinds = {"proposal": "提案", "clarification": "澄清", "answer": "文字", "error": "错误"}
    for row in rows:
        index = row["index"]
        actual = row["actual"]
        detail = (actual.get("reply") or actual.get("error", "")).replace("|", "｜").replace("\n", " ")
        if len(detail) > 80:
            detail = detail[:80] + "…"
        verdict = "命中" if row["correct"] else "未命中"
        lines.append(f"| [{index:02d}]({index:02d}/result.json) | {row['message']} | {names[row['expected']]} | "
                     f"{kinds[row['kind']]} · {detail} | {verdict} | {row['requests']} |")
    with (root / "report.md").open("x", encoding="utf8") as f:
        f.write("\n".join(lines) + "\n")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--live", action="store_true", help="Send up to 150 billed DeepSeek Flash text requests")
    modes.add_argument("--report-only", action="store_true", help="Verify and render a saved run without requests")
    args = parser.parse_args()
    root = args.directory.resolve()
    if args.report_only:
        write_review(root)
        return
    if len(CASES) != 50:
        raise ValueError("Expected the frozen 50-case set")
    root.mkdir(parents=True, exist_ok=False)
    os.environ.update(LITTLE_CREW_OUT_ROOT=str(root / "out"), LITTLE_CREW_RUNS_DIR=str(root / "runs"))
    with ExitStack() as stack:
        fixtures(stack)
        endpoint, provider = "", "offline"
        if args.live:
            client = dialogue.select_client(MODEL)
            client.require_license()
            backend = client.spec.backends[0]
            endpoint = backend.endpoint.rstrip("/") + backend.path
            if backend.insecure_tls or not endpoint.startswith("https://") or os.environ.get(net.ENV_NO_VERIFY):
                raise ValueError("Verified HTTPS is required")
            provider = dialogue.provider_hash(client)
        else:
            stack.enter_context(patch.object(dialogue, "select_client", side_effect=lambda _: SimpleNamespace(
                model_id=MODEL, spec=SimpleNamespace(display_name="offline"))))
            stack.enter_context(patch.object(dialogue, "provider_hash", return_value=provider))
        save(root / "config.json", {"mode": "live" if args.live else "offline", "model": MODEL,
             "providerHash": provider, "limit": LIMIT, "casesHash": sha256(json.dumps(CASES).encode()).hexdigest(),
             "tools": "production workflow v2", "effort": "low", "catalog": "offline fixture"})
        def run(i):
            run_case(root, i, CASES[i-1][0], provider, endpoint, args.live)
        if args.live:
            with ThreadPoolExecutor(max_workers=3) as pool:
                list(pool.map(run, range(1, 51)))
        else:
            for i, (message, output, fields, _) in enumerate(CASES, 1):
                def fake(client, messages, *, before_request, **kwargs):
                    before_request()
                    intent = {"output": output, "prompt": message, **fields}
                    yield {"tool_calls": [{"id": "case", "function": {"name": "edit_canvas",
                           "arguments": json.dumps({"creation": intent})}}]}
                with patch.object(dialogue, "_stream", fake):
                    run(i)
    report(root)
    write_review(root)


if __name__ == "__main__":
    main()
