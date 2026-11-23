"""兼容旧入口，为场记职位装配单镜视觉检查。"""

from typing import Any

from little_crew.agent.roles import continuity_supervisor as _role
from little_crew.agent.roles.continuity_supervisor import (
    CROSS_PAIR_MAX,
    DEFAULT_MAX_SHOTS,
    RERENDER_KINDS,
    cross_shot_audit,
    side_by_side,
)


class QcInspector(_role.QcInspector):
    def __init__(self, *, client: Any = None, max_shots: int = DEFAULT_MAX_SHOTS) -> None:
        from little_crew.review.vision_review import review

        super().__init__(review_images=review, client=client, max_shots=max_shots)


def __getattr__(name):
    return getattr(_role, name)
