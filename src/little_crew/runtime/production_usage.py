"""Read-only estimate of new image calls for a director chain, before retries and cache hits."""
from little_crew.runtime import canvas_models
from little_crew.runtime.director_season import _asset_review, _frame_sources


def _scene_calls(service, edit):
    try:
        if service.startswith(canvas_models.REGISTRY_IMAGE):
            backend = canvas_models.registered_image_backend(service, "scene_designer")
        else:
            from little_crew.models.http_image import select_image_backend
            backend = select_image_backend(service)
    except (ValueError, OSError, KeyError):
        # The adapter cannot be resolved yet. Report a range, never assume free reuse.
        return 1, 3
    if not canvas_models.image_reference_limit(backend):
        return 1, 1
    uploads = edit.get("referenceImages") or ([edit["referenceImage"]] if edit.get("referenceImage") else [])
    # A single uploaded original replaces stage A. The other two views are still rendered.
    calls = 2 if len(uploads) == 1 else 3
    return calls, calls


def estimate(series, media, ctx, plan, ready, scope, *, assets=None):
    """Use the dispatcher's dependency closure and series matcher, not the raw product list."""
    ready = set(ready)
    frames = [n for n in plan["nodes"] if n["artifact"] == "shot.image"]
    needed = _frame_sources(ctx, plan, frames, ready)
    edits = ctx["edits"]
    pending = [n for n in plan["nodes"] if n["artifact"] in canvas_models.REFERENCE_PROMPT_PRODUCTS
               and n["id"] not in ready and (needed is None or n["id"] in needed)]
    if assets is None:
        assets = _asset_review(series, media, {"nodes": pending}, edits)
    reviews = {r["node"]: r["mode"] for r in assets}
    done = sum(n["id"] in ready for n in frames)
    adopted = sum(bool(edits.get(n["id"], {}).get("adoptReference")) for n in frames if n["id"] not in ready)
    outstanding = scope["frames"] - done - adopted
    totals = {"character": 0, "scene": 0, "prop": 0}
    reused = uncertain = 0
    for node in pending:
        kind, key = node["artifact"], node["id"]
        edit = edits.get(key, {})
        if (edit.get("adoptReference") or (edit.get("seriesAssetId") and not edit.get("seriesRevision")
                and reviews.get(key) == "selected") or (reviews.get(key) == "reusable"
                and not edit.get("seriesReferenceIds"))):
            reused += 1
        elif kind == "scene.image":
            lo, hi = _scene_calls(scope["imageService"], edit)
            totals["scene"] += lo
            uncertain += hi - lo
        else:
            totals["prop" if kind == "prop.image" else "character"] += 1
    total = outstanding + sum(totals.values())
    return dict(episode=scope["episode"], expanded=needed is not None, frames=outstanding, ready=done,
                adopted=adopted, reuse=reused, references=totals, low=total, high=total + uncertain)
