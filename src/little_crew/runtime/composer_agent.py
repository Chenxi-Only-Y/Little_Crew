"""兼容旧入口，为配乐职位装配音乐素材解析能力。"""

from little_crew.agent.roles.audio_music import ComposerAgent as _ComposerAgent


class ComposerAgent(_ComposerAgent):
    def __init__(self, *, ffmpeg: str = "ffmpeg", mood: str = "") -> None:
        from little_crew.runtime.music_bed import resolve

        super().__init__(resolve_music=resolve, ffmpeg=ffmpeg, mood=mood)
