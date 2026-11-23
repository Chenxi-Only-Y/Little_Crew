"""首帧设计师接收镜头表，委托运行时的图像通道交付首帧。"""

from little_crew.agent.crew_spec import AgentSpec, Department, ExecutionKind, Stage
from little_crew.agent.protocol import CallResult

CAPABILITY = "shot.first_frame"
SPEC = AgentSpec(
    agent_id="first_frame_designer", crew_title="首帧设计师", crew_title_en="First Frame Designer",
    department=Department.CAMERA, stage=Stage.RENDER, execution=ExecutionKind.IMAGE_GEN,
    capabilities=(CAPABILITY,), requires=("shot.list",), produces=("shot.image",),
    real_world_duty="根据镜头表和资产为指定镜头制作首帧，交给摄影师生成视频。",
    mandatory=True,
)


class FirstFrameDesigner:
    def __init__(self, render):
        self.render = render

    def __call__(self, *, envelope, runtime) -> CallResult:
        shots = envelope.payload.get("shot.list")
        if shots is None:
            return CallResult.fail("F-INPUT", "首帧设计师需要镜头表")
        return CallResult.success({"shot.image": self.render(shots)})


IMPLEMENTATIONS = {"render": FirstFrameDesigner}
