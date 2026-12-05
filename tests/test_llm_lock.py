"""Check that backend limits cover both text and vision requests."""
from __future__ import annotations

import inspect
import sys
from concurrent.futures import ThreadPoolExecutor
from threading import Event

from little_crew.agent.llm import LlmClient, model_spec_for
from little_crew.models.concurrency import backend_slot, local_model_slot
from little_crew.models.spec import Backend, BackendKind


def overlaps(backend: Backend, model: str, *, timeout: float) -> bool:
    release, first, second = Event(), Event(), Event()

    def call(entered: Event) -> None:
        with backend_slot(backend, model):
            entered.set()
            assert release.wait(3)

    with ThreadPoolExecutor(max_workers=2) as workers:
        first_job = workers.submit(call, first)
        try:
            assert first.wait(2)
            second_job = workers.submit(call, second)
            concurrent = second.wait(timeout)
        finally:
            release.set()
        first_job.result()
        second_job.result()
    return concurrent


def main() -> int:
    glm = model_spec_for("GLM-5.3-flash").backends[0]
    cloud = model_spec_for("deepseek-flash").backends[0]
    local = Backend(BackendKind.HTTP, endpoint="http://localhost:11434")
    checks = {
        "同一个受限云端模型共享锁": backend_slot(glm, "glm") is backend_slot(glm, "glm"),
        "同一端点的不同模型各自排队": backend_slot(glm, "glm") is not backend_slot(glm, "other"),
        "GLM 同模型调用串行": not overlaps(glm, "GLM-5.3-flash", timeout=.15),
        "DeepSeek 同模型调用并行": overlaps(cloud, "deepseek-flash", timeout=2),
        "文本和图文共用请求入口": all("_post_with_retry(" in inspect.getsource(method)
                               for method in (LlmClient.chat, LlmClient.chat_image)),
        "LLM 请求入口使用通道锁": "with backend_slot(backend, model)" in inspect.getsource(LlmClient._post_with_retry),
        "本机后端共享模型锁": backend_slot(local, "ollama") is local_model_slot(),
    }
    for name, ok in checks.items():
        print(f" [{'v' if ok else 'X'}] {name}")
    passed = sum(checks.values())
    print(f"结果：{passed}/{len(checks)} 通过")
    return int(passed != len(checks))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
