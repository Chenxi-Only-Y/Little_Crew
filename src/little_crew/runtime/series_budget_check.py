"""系列预算、并行预留和概念图离线回归。"""
from __future__ import annotations

import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import patch
from urllib.request import Request

from PIL import Image

from little_crew import net
from little_crew.runtime import scene_concepts, scene_views, series_bible
from little_crew.runtime.report_html import build_report
from little_crew.runtime.series_budget import BudgetExceeded, SeriesBudget, configure


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    results = []

    def check(name, condition):
        results.append(bool(condition))
        print(f" [{'v' if condition else 'X'}] {name}")

    def denied(call):
        try:
            call()
        except BudgetExceeded:
            return True
        return False

    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        parallel = root / "parallel"
        configure(parallel, limit_cny="0.50", episode_limit_cny="0.45", tier3_max=1)
        barrier = Barrier(2)

        def episode(ep):
            budget = SeriesBudget.open(parallel, ep)
            with budget.allocate_scene(ep, [(3, 9), (2, 4), (1, 1)]) as allocation:
                barrier.wait(timeout=10)
                for _ in range(allocation.reserved):
                    allocation.authorize()
                return allocation.tier, allocation.reason

        with ThreadPoolExecutor(max_workers=2) as workers:
            allocations = list(workers.map(episode, ("A", "B")))
        check("并发剧集共享 Tier3 额度和总预算", sorted(tier for tier, _ in allocations) == [1, 3])
        check("降档理由同时指出 Tier3 额度和资金不足",
              any("Tier3" in reason and "余额" in reason for _, reason in allocations))
        audit = configure(parallel)
        check("跨集记账只扣实际派发，预留清零",
              audit["spentCny"] == 0.50 and audit["reservedCny"] == 0 and audit["tier3Used"] == 1)
        winner = audit["tier3SceneKeys"][0]
        budget = SeriesBudget.open(parallel, "C")
        with budget.allocate_scene(winner, [(3, 0)]) as allocation:
            check("同一个 Tier3 场景可以零成本复用，上限计算一次", allocation.tier == 3)

        policy = root / "by_service"
        series_bible.locked_merge(policy, lambda data: data.update(budget={
            "scope": "all", "limitFen": 0, "episodeLimitsFen": {"A": 0}, "tier3Max": 0,
            "channelLimitFen": {"text": 0, "image": 0, "video": 0, "audio": 0},
            "requestMaxFen": {"text": 2, "video:demo-video": 7},
            "chargedFenByEpisode": {"A": {"text": 2, "video": 7}},
        }), strict=True)
        a = SeriesBudget.open(policy, "A")
        chat = Request("https://example.com/v1/chat/completions", b'{"model":"demo-text"}')
        messages = Request("https://example.com/v1/messages", b'{"model":"demo-text"}')
        image = Request("https://api.sudorelay.com/v1/images/generations",
                        b'{"model":"gpt-image-2.6-sunburst","n":1}')
        video = Request("https://example.com/v1/videos/generations", b'{"model":"demo-video"}')
        audio = Request("https://example.com/v1/audio/speech", b'{"model":"demo-audio"}')
        unpriced_image = Request("https://example.com/v1/images/edits", b'{"model":"demo-image"}')
        local = Request("http://127.0.0.1:8100/v1/images/generations", b'{}')
        with patch("urllib.request.urlopen", return_value=object()) as send:
            with net.request_budget(a.authorize_request):
                net.urlopen(chat)
                net.urlopen(messages)
                net.urlopen(video)
                net.urlopen(audio)
                net.urlopen(unpriced_image)
                check("旧全渠道限额不再拦截各类云端请求", send.call_count == 5)
                check("旧账仍可查询，旧限额不转为出图额度", a.status()["spentCny"] == 0.09
                      and a.status()["limitCny"] is None and a.status()["requestMaxCny"] == {})
            configure(policy, config={"scope": "images", "limitCny": "0.05", "episodeLimitsCny": {"A": "0"},
                                      "requestMaxCny": {"text": "0.02"}})
            with net.request_budget(a.authorize_request):
                check("独立出图预算仍检查单集额度", denied(lambda: net.urlopen(image)) and send.call_count == 5)
                net.urlopen(chat)
                net.urlopen(local)
                check("独立出图预算不影响文本与本地服务", send.call_count == 7 and a.status()["spentCny"] == 0.09)
            b = SeriesBudget.open(policy, "B")
            with net.request_budget(b.authorize_request):
                net.urlopen(image)
                check("历史非图片用量不占出图额度", b.status()["remainingCny"] == 0 and send.call_count == 8)

        views_root = root / "views"
        configure(views_root, config={"limitCny": "0.20", "tier3SeriesMax": 0})
        view_budget = SeriesBudget.open(views_root, "V")
        calls = []

        def render(prompt, dst):
            dst.parent.mkdir(parents=True, exist_ok=True)
            Image.new("RGB", (32, 20), (40, 60, 80)).save(dst)
            calls.append(prompt)
            return {"ok": True, "out": str(dst)}

        def edit(reference, prompt, dst):
            assert reference.is_file()
            return render(prompt, dst)

        shot = SimpleNamespace(scene_id="S01")
        view_result = scene_views.generate(
            scene_cards={}, shots=[shot], director_plan={}, workdir=views_root, enabled=True,
            tiers={"S01": 3}, t2i=render, edit=edit, checker=lambda _path: "yes", budget=view_budget)
        scene = view_result["scenes"]["S01"]
        check("QC 重试不会耗尽其他首轮视图的预留",
              scene["tier"] == 2 and len(calls) == 4 and all(row["ok"] for row in scene["images"]))
        check("预算拒绝追加重试时保留首轮文件并给出原因",
              all(row["qcRetrySkipped"] and row["tries"] == 1 for row in scene["images"]))

        concepts_root = root / "concepts"
        configure(concepts_root, limit_cny="0.10")
        concept_budget = SeriesBudget.open(concepts_root, "C")
        draft = {"scenes": [{"id": "S01", "heading": "车站"}, {"id": "S02", "heading": "街道"}]}
        args = dict(script=draft, shots=[shot], card_for=lambda _: {"space": "玻璃与钢构"},
                    scene_views=view_result, budget=concept_budget, t2i=render, edit=edit)
        first = scene_concepts.generate(concepts_root, **args)
        check("每个剧本场次一张，包含没有入选镜头的场次",
              first["ready"] == 2 and Path(concepts_root, "delivery/scenes/S02/concept.png").is_file())
        check("复用空景图作参考，并输出独立终稿提示词",
              bool(first["scenes"]["S01"]["reference"]) and "概念终稿" in calls[-2])
        repeated = scene_concepts.generate(concepts_root, **args)
        check("概念图可无开销复跑",
              all(row["status"] == "reused" for row in repeated["scenes"].values())
              and concept_budget.status()["spentCny"] == 0.10)
        report = build_report(concepts_root).read_text(encoding="utf-8")
        check("报告可打开逐场 PNG", "逐场终稿概念图" in report and "scenes/S02/concept.png" in report)
        updated = scene_concepts.generate(concepts_root, **args, style="新的画风")
        check("换画风后余额不足时报告跳过，旧图不冒充成品",
              updated["ready"] == 0 and all(row["status"] == "skipped" for row in updated["scenes"].values())
              and "scenes/S02/concept.png" not in build_report(concepts_root).read_text(encoding="utf-8"))
        disabled = configure(concepts_root, config={"enabled": False})
        check("预算可停用，历史记账保留在系列台账中",
              not disabled["enabled"] and SeriesBudget.open(concepts_root, "C") is None
              and series_bible.load(concepts_root)["budget"]["chargedFenByEpisode"]["C"]["concept"] == 10)

    print(f"结果：{sum(results)}/{len(results)} 通过")
    return 0 if all(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
