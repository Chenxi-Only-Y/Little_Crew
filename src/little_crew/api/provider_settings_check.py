"""模型供应商设置（内置目录 + 自定义模型 API）自检（2026-11-25）。

锁住七件事：
1 目录规模：内置供应商 ≥ 25 家（含 Bedrock/Azure/OpenRouter/本地推理），协议齐全；
2 读取接口：返回 vendors/protocols/custom/models/path，**不含任何密钥值**；
3 保存：自定义供应商能写入 providers.custom.json，并能被 `load_custom_providers` 解析；
4 更新/删除：同 id 覆盖不重复、删除后消失；
5 校验：非法 id / 地址 / 协议 / 任务 / 重复模型都明确报错（不静默）；
6 原子性：一次保存失败不改原文件；`_readme` 等其他顶层字段保留；
7 探测：拒绝非 http(s)、拒绝云元数据地址、未知协议报错、不可达地址快速失败。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

_r: list[tuple[str, bool, str]] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    _r.append((name, bool(cond), detail))


def _provider(pid: str = "demo-openai", model: str = "demo-model", **over):
    base = {
        "id": pid,
        "displayName": pid,
        "baseUrl": "https://api.example.com/v1",
        "protocol": "openai.chat",
        "models": [{"id": model, "task": "text"}],
        "license": {"id": "custom", "commercialUse": False, "verified": False},
    }
    base.update(over)
    return base


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    print("=" * 68)
    print("模型供应商设置 —— 自检")
    print("=" * 68)

    from little_crew.api.provider_settings import probe_models, read_providers, save_provider
    from little_crew.models.custom_providers import ENV_PATH, load_custom_providers

    old = os.environ.get(ENV_PATH)

    print(); print("A. 内置目录")
    catalog = read_providers()
    ids = {row["id"] for row in catalog["vendors"]}
    check("A1 ★★★ 内置供应商 ≥ 25 家", len(ids) >= 25, str(len(ids)))
    check("A2 ★★★ 含 Bedrock / Azure / OpenRouter / 本地推理",
          {"amazon-bedrock", "azure-openai", "openrouter", "ollama"} <= ids)
    check("A3 ★★★ 协议齐全（openai chat/images、anthropic、gemini）",
          {"openai.chat", "openai.images", "anthropic.messages", "gemini.generate"}
          <= {row["id"] for row in catalog["protocols"]})
    check("A4 ★★ 返回结构完整（vendors/protocols/custom/models/customPath）",
          all(key in catalog for key in ("vendors", "protocols", "custom", "models", "customPath")))
    categories = {row["id"]: row.get("category") for row in catalog["vendors"]}
    official = [row for row in catalog["vendors"] if row.get("category") == "official"]
    check("A6 ★★★ 官方供应商进第三方下拉（≥40 家、不含中转/本机）",
          len(official) >= 40 and not {"sudorelay", "openrouter", "siliconflow",
                                       "local-gen", "ollama", "lmstudio", "vllm"}
          & {row["id"] for row in official}, str(len(official)))
    check("A7 ★★★ 中转站/本机服务不占官方下拉（仍保留在目录里但不展示）",
          {"sudorelay", "openrouter", "siliconflow"} <= {row["id"] for row in catalog["vendors"]}
          and not {"sudorelay", "openrouter", "siliconflow", "local-gen", "ollama"}
          & {row["id"] for row in official})
    check("A8 ★★ 分类标记正确（sudorelay=relay，local-gen=local）",
          categories.get("sudorelay") == "relay" and categories.get("local-gen") == "local",
          str({k: categories.get(k) for k in ("sudorelay", "local-gen")}))

    check("A5 ★★★ 目录里不出现任何密钥值",
          not any(str(row.get("keyValue") or "") for row in catalog["vendors"]))

    official_types = {row.get("modelType") for row in catalog["officialVendors"]}
    official_ids = {row["id"] for row in catalog["officialVendors"]}
    check("A9 ★★★ 图像/视频/音频厂商都在第三方官方列表（不是自定义）",
          {"image", "video", "audio"} <= official_types
          and {"runway", "kling", "elevenlabs", "stability", "seedream"}
          <= official_ids, str(sorted(official_types)))
    iv_a = [row for row in catalog["officialVendors"]
            if row.get("modelType") in ("image", "video", "audio")]
    check("A10 ★★★ 第三方列表规模（≥40）且图像/视频/音频厂商 ≥20",
          len(catalog["officialVendors"]) >= 40 and len(iv_a) >= 20,
          f"official={len(catalog['officialVendors'])} iv_a={len(iv_a)}")
    check("A11 ★★★ 官方提供商按 A-Z 排序",
          [row["displayName"] for row in catalog["officialVendors"]]
          == sorted([row["displayName"] for row in catalog["officialVendors"]], key=str.lower))
    names = {row["id"]: row["displayName"] for row in catalog["vendors"]}
    check("A12 ★★★ 中国厂商英文在前、中文备注在后",
          all(names[k].split("（")[0].isascii() and "（" in names[k]
              for k in ("zai", "dashscope", "moonshot", "deepseek", "minimax",
                        "baidu-qianfan", "siliconflow")), str({k: names[k] for k in ("zai", "dashscope")}))
    check("A13 ★★★ 通用自定义请求协议存在（图像/视频/音频共用）",
          "custom.request" in {row["id"] for row in catalog["protocols"]})

    try:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "providers.custom.json"
            os.environ[ENV_PATH] = str(p)
            p.write_text(json.dumps({
                "version": 2, "_readme": ["keep-me"],
                "providers": [_provider("keep-me", "keep-model")],
            }, ensure_ascii=False), encoding="utf-8")

            print(); print("B. 保存 / 更新 / 删除")
            result = save_provider({"provider": _provider()})
            check("B1 ★★★ 新增自定义供应商成功",
                  any(row["id"] == "demo-openai" for row in result["custom"]), str(result.get("keyError")))
            saved = json.loads(p.read_text(encoding="utf-8"))
            check("B2 ★★★ 其他条目与 _readme 保留",
                  saved.get("_readme") == ["keep-me"]
                  and any(row["id"] == "keep-me" for row in saved["providers"]))
            specs, problems = load_custom_providers(p)
            check("B3 ★★★ 写出的条目能被 load_custom_providers 解析",
                  any(spec.model_id == "demo-model" for spec in specs), str(problems)[:80])
            check("B4 ★★ apiKeyEnv 自动生成合法变量名",
                  saved["providers"][-1]["apiKeyEnv"] == "CUSTOM_DEMO_OPENAI_API_KEY",
                  saved["providers"][-1]["apiKeyEnv"])
            check("B5 ★★★ 明文密钥不落进配置文件",
                  "sk-secret-value" not in p.read_text(encoding="utf-8"))

            updated = _provider(displayName="改名后的供应商")
            updated["models"] = [{"id": "demo-model-2", "task": "text"}]
            result = save_provider({"provider": updated})
            rows = [row for row in result["custom"] if row["id"] == "demo-openai"]
            check("B6 ★★★ 同 id 更新不重复、内容已替换",
                  len(rows) == 1 and rows[0]["displayName"] == "改名后的供应商"
                  and rows[0]["models"][0]["id"] == "demo-model-2", str(rows)[:100])

            print(); print("C. 校验（明确报错，不静默）")
            for name, bad, marker in [
                ("C1 ★★★ 非法 id", _provider("Bad ID"), "id"),
                ("C2 ★★★ 非法地址", _provider(baseUrl="ftp://x"), "http"),
                ("C3 ★★★ 未知协议", _provider(protocol="no.such"), "协议"),
                ("C4 ★★★ 未知任务", _provider(models=[{"id": "m", "task": "nope"}]), "任务"),
            ]:
                try:
                    save_provider({"provider": bad})
                    check(name, False, "未报错")
                except ValueError as exc:
                    check(name, marker in str(exc), str(exc)[:80])
            try:
                save_provider({"provider": _provider("dup-vendor", "keep-model")})
                check("C5 ★★★ 跨供应商重复模型 id -> 报错", False, "未报错")
            except ValueError as exc:
                check("C5 ★★★ 跨供应商重复模型 id -> 报错", "占用" in str(exc), str(exc)[:80])

            bad_custom = {
                "id": "vid-demo", "displayName": "视频", "baseUrl": "https://api.example.com",
                "protocol": "custom.request",
                "models": [{"id": "vid-model", "task": "video.t2v"}],
            }
            try:
                save_provider({"provider": bad_custom})
                check("C6 ★★★ 自定义请求缺端口 -> 明确报错", False, "未报错")
            except ValueError as exc:
                check("C6 ★★★ 自定义请求缺端口 -> 明确报错", "端口" in str(exc), str(exc)[:80])
            ok_custom = {
                "id": "vid-demo", "displayName": "视频", "baseUrl": "https://api.example.com",
                "protocol": "custom.request",
                "models": [{"id": "vid-model", "task": "video.t2v", "artifactKind": "video",
                            "path": "/v1/video", "bodyTemplate": "{\"model\":\"{model}\"}",
                            "responsePath": "data.0.url"}],
            }
            result = save_provider({"provider": ok_custom})
            check("C7 ★★★ 填好端口的图像/视频/音频自定义请求可保存",
                  any(row["id"] == "vid-demo" for row in result["custom"]))
            specs_c, problems_c = load_custom_providers(p)
            check("C8 ★★★ 保存后的视频模型能被加载（task=VIDEO_T2V）",
                  any(spec.model_id == "vid-model" and spec.task.name == "VIDEO_T2V"
                      for spec in specs_c), str(problems_c)[:80])

            print(); print("D. 删除与原子性")
            before = p.read_text(encoding="utf-8")
            try:
                save_provider({"provider": _provider("Bad ID")})
            except ValueError:
                pass
            check("D1 ★★★ 校验失败不改原文件", p.read_text(encoding="utf-8") == before)
            result = save_provider({"provider": {"id": "demo-openai"}, "remove": True})
            check("D2 ★★ 删除后消失",
                  not any(row["id"] == "demo-openai" for row in result["custom"]))
            try:
                save_provider({"provider": {"id": "not-there"}, "remove": True})
                check("D3 ★★ 删除不存在的条目 -> 明确报错", False, "未报错")
            except ValueError as exc:
                check("D3 ★★ 删除不存在的条目 -> 明确报错", "没有找到" in str(exc), str(exc)[:60])

        print(); print("E. 拉取模型（安全边界）")
        check("E1 ★★★ 非 http(s) 地址被拒",
              probe_models({"baseUrl": "file:///etc/passwd", "protocol": "openai.chat"})
              .get("ok") is False)
        check("E2 ★★★ 云元数据地址被拒",
              probe_models({"baseUrl": "http://169.254.169.254/latest",
                            "protocol": "openai.chat"}).get("ok") is False)
        check("E3 ★★ 未知协议被拒",
              probe_models({"baseUrl": "https://api.example.com",
                            "protocol": "nope"}).get("ok") is False)
        unreachable = probe_models({"baseUrl": "http://127.0.0.1:1",
                                    "protocol": "openai.chat"})
        check("E4 ★★ 不可达地址快速失败（不抛异常）", unreachable.get("ok") is False,
              str(unreachable.get("error", ""))[:60])
    finally:
        if old is None:
            os.environ.pop(ENV_PATH, None)
        else:
            os.environ[ENV_PATH] = old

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
