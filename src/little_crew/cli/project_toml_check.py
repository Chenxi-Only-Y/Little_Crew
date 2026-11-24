"""`config/project.toml` 与代码常量的一致性自检（2026-11-23）。

## 为什么需要它

这份配置文件**运行期没有读取者**（`src/` 里没有 `tomllib`）。它的价值是
"设计目标与实测结论的记录"，但记录一旦与代码漂移，就变成**会误导人的文档** ——
2026-11-23 实测就发现：QC-5 权重写着 0.30/0.25，代码是 0.40/0.05；
`pass_threshold` 写着 80，代码是 65；维度名还叫 `executability`（代码是 `feasibility`）。

两条路：接线（会改运行行为，牵连大量阈值用例）或**锁住一致性**。
这里选后者：不改行为，只保证"写下来的数字 = 代码里的数字"。
同一模式在 `review/voice_cast_check.py` 已有先例（`ALIGN_TOLERANCE` 同源断言）。

## 不检查什么

`[production.resolution]`、`[budget]`、`[execution]`、`[cache]`、`[checkpoint]`
里的值目前没有对应的单一代码常量（散在 registry / series_budget / render_policy），
断言它们会变成"为了过检查而写死"，所以只锁上面这几项。
"""
from __future__ import annotations

import sys
import tomllib
from pathlib import Path

_r = []


def check(name, cond, detail=""):
    _r.append((name, bool(cond), detail))


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    print("=" * 68)
    print("config/project.toml 与代码一致性 —— 自检")
    print("=" * 68)

    root = Path(__file__).resolve().parents[3]
    path = root / "config" / "project.toml"
    if not path.is_file():
        print(f"  X 找不到 {path}")
        print("结果：0/1 通过")
        return 1
    cfg = tomllib.loads(path.read_text(encoding="utf-8"))

    from little_crew.agent.messages import (
        DEFAULT_QC5_WEIGHTS,
        MAX_CHARACTERS_PER_SHOT,
        SELF_REPORT_TOLERANCE,
        Dimension,
    )
    from little_crew.agent.orchestrator import PASS_THRESHOLD
    from little_crew.runtime.video import FPS
    from little_crew.version import VERSION

    scoring = (cfg.get("gates") or {}).get("scoring") or {}
    production = cfg.get("production") or {}

    print(); print("A. 门禁权重与阈值")
    want_weights = {d.value: round(float(v), 4) for d, v in DEFAULT_QC5_WEIGHTS.items()}
    got_weights = {k: round(float(v), 4) for k, v in scoring.items()
                   if k in want_weights}
    check("A1 ★★★ QC-5 五个权重与代码一致", got_weights == want_weights,
          f"toml={got_weights} code={want_weights}")
    stray = sorted(set(scoring) - set(want_weights) - {
        "pass_threshold", "human_review_threshold", "max_self_report_deviation",
        "max_review_rounds"})
    check("A2 ★★ 没有遗留的旧维度名（如 executability）", not stray, str(stray))
    check("A3 ★★★ pass_threshold 与代码一致",
          float(scoring.get("pass_threshold", -1)) == float(PASS_THRESHOLD),
          f"{scoring.get('pass_threshold')} vs {PASS_THRESHOLD}")
    check("A4 ★★ 自报分容差与代码一致",
          float(scoring.get("max_self_report_deviation", -1)) == float(SELF_REPORT_TOLERANCE),
          f"{scoring.get('max_self_report_deviation')} vs {SELF_REPORT_TOLERANCE}")
    check("A5 ★★ scoring 的键都是合法维度名",
          set(got_weights) == {d.value for d in Dimension},
          f"{sorted(got_weights)} vs {sorted(d.value for d in Dimension)}")

    print(); print("B. 生产规格")
    check("B1 ★★★ fps 与 runtime.video.FPS 一致",
          int(production.get("fps", -1)) == int(FPS),
          f"{production.get('fps')} vs {FPS}")
    check("B2 ★★★ max_characters_per_shot 与代码一致",
          int(production.get("max_characters_per_shot", -1)) == int(MAX_CHARACTERS_PER_SHOT),
          f"{production.get('max_characters_per_shot')} vs {MAX_CHARACTERS_PER_SHOT}")
    check("B3 ★★ [project].version 与 version.py 一致",
          str((cfg.get("project") or {}).get("version")) == VERSION,
          f"{(cfg.get('project') or {}).get('version')} vs {VERSION}")

    n = sum(1 for _, ok, _ in _r if ok)
    print()
    for name, ok, detail in _r:
        print(f" [{'v' if ok else 'X'}] {name}")
        if detail and not ok:
            print(f"       {detail}")
    print("=" * 68)
    print(f"结果：{n}/{len(_r)} 通过")
    return 0 if n == len(_r) else 1


if __name__ == "__main__":
    raise SystemExit(main())
