"""Cooperative pause state shared by the workflow coordinator and provider workers."""

from __future__ import annotations

from threading import Condition
from typing import Any

from little_crew.models.concurrency import local_model_slot
from little_crew.runtime.run_registry import Run


class WorkflowControl:
    def __init__(self, run: Run, condition: Condition, state: dict[str, Any]) -> None:
        self.run = run
        self.condition = condition
        self.state = state
        self.parked: set[str] = set()
        self.waiters = 0

    def update(self) -> None:
        effective = (self.state["state"] == "paused" and self.waiters > 0
                     and self.parked.issuperset(self.run.active_node_ids))
        if effective and not self.state.get("pauseEffective"):
            self.run.emit("已暂停")
        self.state["pauseEffective"] = effective

    def boundary(self, node_id: str | None = None, *, defer: bool = False) -> bool | None:
        yielded = False
        with self.condition:
            if self.state["state"] == "paused":
                if defer:
                    return None
                if node_id is not None:
                    self.parked.add(node_id)
                    yielded = local_model_slot().park()
                self.waiters += 1
                self.update()
                try:
                    self.condition.wait_for(lambda: self.state["state"] != "paused")
                finally:
                    self.waiters -= 1
                    if node_id is not None:
                        self.parked.discard(node_id)
                    self.update()
            active = self.state["state"] != "cancelled"
        # Do not wait for another episode while holding the control condition.
        if active and yielded:
            local_model_slot().resume()
        return active
