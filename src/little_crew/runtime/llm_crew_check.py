"""真实 LLM 剧组绑定层自检（2026-11-14，A1 续）。

锁住五件事：
1 `llm=False`：**不动 stubs**（默认规则桩，不花钱）
2 `llm=True`：编剧/剧评人/分镜师/审片被换成真实实现；**分镜师必须成对换**
3 **跨族纪律**：编剧与剧评人同模型 -> 明确失败（不让门禁退化成自我签收）
4 密钥/模型缺失 -> 明确失败（不静默回退规则桩）
5 摘要行**不含密钥明文**（只有掩码）
"""
from __future__ import annotations

import os
import sys
from unittest.mock import patch

_r = []


def check(name, cond, detail=""):
    _r.append((name, bool(cond), detail))


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    print("=" * 66)
    print("真实 LLM 剧组绑定（llm_crew）")
    print("=" * 66)

    from little_crew.agent.crew_stubs import default_crew_stubs
    from little_crew.runtime import llm_crew as LC

    print(); print("A. 默认不换（不花钱）")
    stubs = default_crew_stubs()
    before = dict(stubs)
    info = LC.bind_llm_crew(stubs, llm=False)
    check("A1 ★★★ llm=False 不改 stubs", stubs == before and not info["bound"], "")
    check("A2 ★★ llm=False 返回 ok 且无错误", info["ok"] and not info["error"], "")

    print(); print("B. 换真实实现")
    stubs2 = default_crew_stubs()
    info2 = LC.bind_llm_crew(stubs2, llm=True)
    check("B1 ★★★ 核心三职位被替换",
          all(k in info2["bound"] for k in
              ("screenwriter", "dramaturge", "storyboard_artist")), str(info2["bound"]))
    check("B2 ★★★ 分镜师成对换（否则 LLM 剧本读成 0 镜）",
          "storyboard_artist" in info2["bound"], "")
    check("B3 ★★ 审片也用真实审核方", "review_board" in info2["bound"], "")
    check("B4 ★★ 返回的客户端可打印摘要", bool(info2.get("writer", {}).get("displayName")), "")

    print(); print("C. 纪律与失败语义")
    stubs3 = default_crew_stubs()
    info3 = LC.bind_llm_crew(stubs3, llm=True,
                             llm_model="deepseek-flash", llm_reviewer="deepseek-flash")
    check("C1 ★★★ 编剧与剧评人同模型 -> 明确失败（跨族纪律）",
          info3["ok"] is False and "跨模型族" in info3["error"], info3["error"][:70])
    info4 = LC.bind_llm_crew(default_crew_stubs(), llm=True,
                             llm_model="no-such-llm-model")
    check("C2 ★★★ 未注册模型 -> 明确失败（不静默回退桩）",
          info4["ok"] is False and "无法创建 LLM 客户端" in info4["error"],
          info4["error"][:70])

    print(); print("D. 摘要不泄露密钥")
    raw_key = "fixture-only-deepseek-secret"
    with patch.dict(os.environ, {"DEEPSEEK_API_KEY": raw_key}):
        masked = LC.bind_llm_crew(default_crew_stubs(), llm=True, llm_model="deepseek-flash")
    text = " | ".join(LC.describe_binding(masked))
    check("D1 ★★★ 摘要行有模型名", "deepseek" in text or "编剧" in text, text[:80])
    check("D2 ★★★ 摘要不含完整密钥", raw_key not in text, "")
    check("D3 ★★★ 密钥是掩码形式（含 …）",
          raw_key[:6] + "…" + raw_key[-4:] in text, "")

    print(); print("E. TLS 只对显式声明的供应商放开（2026-11-14 GLM 小修）")
    from little_crew.models.registry import build_default_registry as _reg

    _glm = _reg().get("GLM-5.3-flash")
    _ds = _reg().get("deepseek-flash")
    check("E1 ★★★ GLM 后端声明 insecure_tls（证书链缺中间证书）",
          bool(_glm.backends[0].insecure_tls), "")
    check("E2 ★★★ 其它供应商不放宽（deepseek=False）",
          bool(_ds.backends[0].insecure_tls) is False, "")

    import little_crew.agent.llm as _llm_mod

    _cap: dict = {}

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return b'{"choices":[{"message":{"content":"ok"}}],"usage":{}}'

    _orig = _llm_mod._net.urlopen

    def _fake(req, **kw):
        _cap.update(kw)
        return _Resp()

    try:
        _llm_mod._net.urlopen = _fake
        _llm_mod.LlmClient("GLM-5.3-flash", api_key=raw_key).chat("hi", temperature=0)
    except Exception:                                         # noqa: BLE001
        pass
    finally:
        _llm_mod._net.urlopen = _orig
    check("E3 ★★★ GLM 的 HTTP 调用带 insecure=True（只对这一家）",
          _cap.get("insecure") is True, str(_cap))
    _cap.clear()
    try:
        _llm_mod._net.urlopen = _fake
        _llm_mod.LlmClient("deepseek-flash", api_key=raw_key).chat("hi", temperature=0)
    except Exception:                                         # noqa: BLE001
        pass
    finally:
        _llm_mod._net.urlopen = _orig
    check("E4 ★★★ deepseek 走正常校验（insecure=False）",
          _cap.get("insecure") is False, str(_cap))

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
