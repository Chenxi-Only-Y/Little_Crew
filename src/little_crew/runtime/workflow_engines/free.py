"""Standalone canvas creations. Keep existing storage formats and model checks."""

from __future__ import annotations

from typing import TYPE_CHECKING

from little_crew.agent.messages import ScriptDraft
from little_crew.runtime.node_workflow_media import publish_image
from little_crew.runtime.role_overrides import workflow_role_client

if TYPE_CHECKING:
    from little_crew.runtime.node_workflow_roles import RoleRun


def create_text(run: RoleRun) -> ScriptDraft:
    request = "\n".join(filter(None, (run.node.get("sourceText"), run.params.get("prompt")))).strip()
    if not request:
        raise ValueError("写下要生成的内容，或粘贴一段文字。")
    if run.params.get("model"):
        settings = {k: run.params[k] for k in ("model", "temperature", "reasoningEffort", "maxTokens") if k in run.params}
        client = workflow_role_client(run.node["role"], settings)
        request = client.chat(request, system="按用户要求创作文字。直接给出正文，保留用户要求的格式，不自动改写为剧本或分镜。").text.strip()
        if not request:
            raise ValueError("模型没有返回正文，请修改描述后重试。")
        run.providers.append("free.text/llm")
    else:
        run.providers.append("free.text/input")
    # One editable block, without parsing headings, dialogue or inventing a scene.
    return ScriptDraft(frm="free.text", to="*", episode_id=run.node["episodeId"], title="自由文本",
                       scenes=({"id": "text-001", "index": 1, "heading": "正文", "text": request, "dialogue": []},))


def create_media(run: RoleRun) -> dict:
    from little_crew.runtime.workflow_engines.video import _camera

    draft = run.payload.get("script.draft")
    if draft:
        context = "\n".join(str(row.get("text", "")) for row in draft.scenes)
        run.node = {**run.node, "sourceText": "\n".join(filter(None, (context, run.node.get("sourceText"))))}
    if not (run.node.get("sourceText") or run.params.get("prompt") or run.reference_images()
            or run.node.get("referenceVideo") or any(run.payload.get(k) for k in (
                "character.anchor_set", "scene.image", "prop.image", "shot.image", "workflow.selectedCharacters"))):
        raise ValueError("请填写描述或添加参考素材。")
    if run.output == "shot.video":
        return _camera(run)
    references = [*run.payload.get("workflow.selectedCharacters", ()), *run.payload.get("character.anchor_set", ()), *run.payload.get("prop.image", ()),
                  run.payload.get("scene.image")]
    images = [row["image"].rsplit("/", 1)[-1] for row in references if row and row.get("image")]
    if frame := run.payload.get("shot.image"):
        images.append(frame.name)  # The workflow resolves frame outputs to validated media paths.
    image = run.image("", linked_images=images, require_references=bool(images))
    from little_crew.runtime.frame_finish import publish_frame
    from little_crew.runtime.node_workflow_media import media_path
    from little_crew.runtime.generation_intent import original_brief

    result = {"image": publish_image(run.directory(), image) if run.node.get("adoptReference") else publish_frame(run, image)}
    if run.vision and not run.node.get("adoptReference"):
        from little_crew.runtime.workflow_engines.image import _visual_check
        samples = [("生成图片", media_path(run.directory(), result["image"]))]
        refs = dict.fromkeys([*run.reference_images(), *(media_path(run.directory(), n) for n in images)])
        samples.extend((f"制作参考图 {i}", path) for i, path in enumerate(refs, 1))
        result["visualReview"] = _visual_check(run, samples, original_brief(run.image_prompt("")), what="图片对照验收")
    return result
