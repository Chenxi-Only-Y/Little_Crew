"""Build and check the image IR shared by prompt and reference-image exits."""

from __future__ import annotations

from typing import Any, Mapping, Sequence


def image_request_number(value: object, name: str, default: int, maximum: int) -> int:
    if value is None:
        return default
    if isinstance(value, str) and value.isascii() and value.isdecimal() and len(value) <= 10:
        value = int(value)
    if type(value) is not int or not 1 <= value <= maximum:
        raise ValueError(f"生图参数 {name} 必须是 1–{maximum} 的整数")
    return value


def image_request_ir(request: Mapping[str, Any], *, scope: str = "shot", props: Mapping[str, dict] | None = None) -> dict:
    graph = {
        "irVersion": "little_crew.ir/v1", "graphId": "G-API-IMAGE", "scope": scope, "edges": [],
        "nodes": [
            {"id": "positive", "kind": "prompt.text", "params": {"text": str(request.get("prompt") or "").strip()}},
            {"id": "negative", "kind": "prompt.negative", "params": {"text": str(request.get("negativePrompt") or "")}},
            {"id": "latent", "kind": "latent.empty", "params": {"width": request.get("width", 768),
                                                               "height": request.get("height", 1024)}},
            {"id": "sampler", "kind": "sample.ksampler", "params": {"steps": request.get("steps", 8)}},
        ],
    }
    if props:
        graph["bindings"] = {key: {"kind": "prop", **binding} for key, binding in props.items()}
        graph["constraints"] = [
            {"ref": f"cr_prop_{index}", "enforcement": "hard",
             "assertion": {"op": "token_contains_all", "tokens": [binding["name"]]}}
            for index, binding in enumerate(props.values(), start=1)
        ]
    return graph


def validate_prop_bindings(ir: Mapping[str, Any], references: Sequence[str]) -> None:
    """Enforce named props in the prompt and require every bound image at dispatch."""
    bindings = ir.get("bindings") or {}
    if not isinstance(bindings, Mapping):
        raise ValueError("IR 的资产绑定必须是对象")
    props = [binding for binding in bindings.values() if isinstance(binding, Mapping) and binding.get("kind") == "prop"]
    if not props:
        return
    prompt = next((node.get("params", {}).get("text", "") for node in ir.get("nodes", [])
                   if isinstance(node, Mapping) and node.get("kind") == "prompt.text"), "")
    names = set()
    reference_urls = {f"/v1/workflow-media/{name}" for name in references}
    for binding in props:
        name = binding.get("name")
        if not isinstance(name, str) or not name.strip() or not isinstance(prompt, str) or name not in prompt:
            raise ValueError("IR 道具约束失败：出图描述缺少已绑定的道具名称")
        anchors = binding.get("anchorSet", {})
        if not isinstance(anchors, Mapping) or any(not isinstance(image, str) or image not in reference_urls for image in anchors.values()):
            raise ValueError(f"IR 道具约束失败：缺少「{name}」的已绑定参考图")
        names.add(name)
    constrained = set()
    for constraint in ir.get("constraints", []):
        if not isinstance(constraint, Mapping) or not str(constraint.get("ref", "")).startswith("cr_prop_"):
            continue
        rule = constraint.get("assertion") or {}
        tokens = rule.get("tokens") if isinstance(rule, Mapping) else None
        if (constraint.get("enforcement") != "hard" or not isinstance(tokens, list) or not tokens
                or rule.get("op") != "token_contains_all" or any(not isinstance(token, str) or token not in prompt for token in tokens)):
            raise ValueError("IR 道具约束失败：无效的道具名称断言")
        constrained.update(tokens)
    if constrained != names:
        raise ValueError("IR 道具约束失败：道具名称断言与资产绑定不一致")
