"""道具设计师在画布交付可复用的单件道具参考图。"""

from little_crew.agent.crew_spec import AgentSpec, Department, ExecutionKind, Stage
from little_crew.agent.protocol import CallResult


SPEC = AgentSpec(
    agent_id="prop_designer", crew_title="道具设计师", crew_title_en="Prop Designer",
    department=Department.ART, stage=Stage.ASSET, execution=ExecutionKind.IMAGE_GEN,
    capabilities=("prop.design",), requires=("script.final",), produces=("prop.image",),
    prompt_template="crew.prop_designer.v2",
    real_world_duty="为剧情中的独立道具确定造型、材质和使用状态，交付可复用的参考图。",
)


class PropDesigner:
    def __init__(self, render=None):
        self.render = render

    def __call__(self, *, envelope, runtime=None) -> CallResult:
        if self.render is None:
            return CallResult.fail("F-CONFIG", "道具设计师需要图像渲染通道")
        brief = envelope.payload.get("script.final") or envelope.payload.get("prop.brief")
        if brief is None:
            return CallResult.fail("F-INPUT", "道具设计师需要剧本或道具说明")
        return CallResult.success({"prop.image": self.render(brief)})


IMPLEMENTATIONS = {"render": PropDesigner}


REFERENCE_TEMPLATE = """你是美术组的道具设计师，交付一张可供美术、道具和建模团队使用的单件道具资产设定板。

【主体】
各视图使用同一件道具，锁定轮廓、长宽高比例、可见部件位置、材质、颜色和使用痕迹。依据本次输入确定品类、年代、用途、尺度及 3–6 项识别特征。只采用用户明确提供或有依据的名称、规格、品牌与文字，缺失项留空。道具完整入画，避免多版本混排。

【默认版式】
单张横版 3:2，默认出图 1536×1024。按当前任务的画幅和尺寸排版。
1. 左栏约 38%，放三分之四视角的主视觉。下方可放短标题、用户提供的英文名和极短规格，以及 4–5 个来自主体的材质或色卡。标题尽量短，规格数字只出现一次。
2. 右栏上半部分，放 2–3 张视图，至少两张为正交视图，保持等比例、同基线、完整不裁切。每张图下方只用实际视角对应的短标签，如 FRONT、SIDE、TOP、BACK、PAVILION。
3. 右栏下半部分，放 2–4 个微距特写，优先采用四格 2×2。每格聚焦一项材质、接缝、表面处理或磨损特征，放大细节保持清晰。
用浅灰细分割线、统一留白和对齐组织信息。避免长说明、箭头、尺寸标注线、水印和多余商标。主视图和正交视图使用统一的 18% 中性灰影棚背景和柔光，保留轻微接触阴影。材质反射与粗糙度可信，高光克制。保持画面干净，默认无人物、手和无关背景物件。

【按对象选视图和特写】
载具、机械优先交代前部、侧面和后部外观，突出可见的外壳轮廓、接缝、涂装，以及有依据的比例。可用前 3/4 主图、正前视和真侧视，补一个后部角度。
珠宝、宝石优先交代俯视、侧视或亭部，微距展示切面、腰部、透明度和可见镶嵌。按真实材质确定反射和色散。
装备、工具用正面和侧面交代外形，选取外壳材质、边缘磨损和可辨识饰纹等外观细节。
手持器物、家具按用途选择正面、侧面、俯视或底部，突出材料、连接细节和关键使用痕迹。尺度参照以用户给定资料为准。

【参考图与本次要求】
按图片 1、图片 2 的上传顺序和用户指定的范围取用形制、材质、颜色或细节。用户请求局部改图时，保留原板版式和其余设计，只修改指定项，并同步所有能看到该部位的视图。用户明确指定的画幅、视图、文字和本次修改要求优先；剧本与美术资料补充年代、用途和风格。
交付前核对主体一致、正交视图同比例同基线、细节格可读，以及已提供的名称、数字和标签准确。"""
