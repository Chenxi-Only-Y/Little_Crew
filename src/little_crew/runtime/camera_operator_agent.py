"""兼容旧入口，为摄影职位装配视频渲染能力。"""

from little_crew.agent.roles.camera_operator import CameraOperatorAgent as _CameraOperatorAgent


class CameraOperatorAgent(_CameraOperatorAgent):
    def __init__(self, *, backend: str = "kenburns", ffmpeg: str = "ffmpeg",
                 size: tuple[int, int] = (768, 1024), fps: int = 24) -> None:
        from little_crew.runtime.video_operator import render

        super().__init__(render_clip=render, backend=backend, ffmpeg=ffmpeg, size=size, fps=fps)
