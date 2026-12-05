"""Local dialogue routing and explicit follow-ups for the director."""

from __future__ import annotations

import re


_CONFIRM = re.compile(r"确认|同意|批准|继续执行|confirm|approve", re.I)
_GREETING = re.compile(r"你好(?:呀|啊)?|您好|嗨|哈喽|在吗|早上好|晚上好|hi|hello", re.I)
_GREETING_PREFIX = re.compile(r"^(?:你好(?:呀|啊)?|您好|嗨|哈喽|hi|hello)[，,：:。！!\s]+(?=\S)", re.I)
_THANKS = re.compile(r"谢谢(?:你|啦)?|感谢|多谢|辛苦了|thanks|thank you", re.I)
_ACK = re.compile(r"好(?:的|吧|啊)?|行(?:吧|了)?|收到|知道了|明白了|嗯嗯|ok", re.I)
_META = re.compile(r"^(?:请问[，, ]*)?(?:(?:你|小导|总导演)[，, ]*(?:是(?:谁|什么)|叫(?:什么|啥)|能做什么|会做什么|能帮我(?:做)?什么|负责什么)|"
                   r"(?:小导|总导演)(?:怎么用|有什么用|能干什么)|你能干(?:啥|什么)|你有什么功能|怎么用你)")
_EXPLAIN = re.compile(r"啥|啊|嗯|什么|什么意思|怎么回事|什么情况|为啥|为什么|没听懂")
_REJECT = re.compile(r"不是(?:这个|这样|这个意思)?|不对|不是我想要的|换个方向")
_DEFAULT = re.compile(r"随便|你定(?:吧)?|你决定(?:吧)?|都行|听你的|默认(?:吧)?")


def facts(snapshot: dict) -> str:
    nodes = snapshot["nodeCount"]
    if not nodes:
        return "这集的画布还没有节点。"
    retained = snapshot.get("retainedCount", 0)
    previous = f"另有 {retained} 个节点保留了上一版产物。" if retained else ""
    return f"这集有 {nodes} 个节点，{snapshot['readyCount']} 个已完成。{previous}"


def choices(expectation: dict) -> list[dict[str, str]]:
    kind = expectation["kind"]
    if kind == "count":
        number = expectation["value"]
        actions = [(f"{number} 个镜头", "镜头数"), (f"{number} 个场次", "场次数"), ("先看当前进度", "查看本集进度")]
    elif kind == "theme":
        actions = [("失而复得", "主题：失而复得"), ("人与城市", "主题：人与城市"), ("用默认主题", "随便")]
    elif kind == "target":
        actions = [("查看当前节点", "查看当前节点"), ("查看本集进度", "查看本集进度"), ("查看审片结论", "查看审片结论")]
    else:
        actions = [("看本集进度", "查看本集进度"), ("看选中节点", "查看当前节点"), ("做一支短片", "帮我做一支60秒短片")]
    return [{"label": label, "message": message} for label, message in actions]


def clarification(reply: str, expectation: dict | None = None, *, options: bool = False) -> dict:
    result = {"kind": "clarification", "reply": reply, "modelSuggested": False}
    if expectation:
        result["awaiting"] = expectation
        if options:
            result["choices"] = choices(expectation)
    return result


def route(message: str, snapshot: dict, waiting: dict | None, *, force_model: bool, attached: bool,
          pending: bool) -> tuple[str | None, str, dict | None]:
    """Return a local reply or a normalized message for the existing task gateway."""
    text = message.strip().rstrip("。！？?!.~～ ")
    if _CONFIRM.fullmatch(text):
        reply = "点待确认卡上的按钮即可确认。我会按卡片上的范围和费用执行。" if pending else "现在没有待确认的操作。你可以先让我拟一份计划。"
        return "confirm", message, clarification(reply)
    if force_model or attached:
        return None, message, None
    if _GREETING.fullmatch(text):
        return "smalltalk", message, clarification("你好。" + facts(snapshot) + "今天想先推进哪一步？")
    if _THANKS.fullmatch(text):
        return "smalltalk", message, clarification("不客气。等你下一步安排。")
    if _ACK.fullmatch(text):
        if pending:
            return "smalltalk", message, clarification("收到。等你核对卡片上的范围，再点确认。")
        return "smalltalk", message, clarification("收到。有下一步安排的话直接告诉我。")
    if _META.search(text):
        return "meta", message, clarification("我是小导。" + facts(snapshot) + "我能查项目和产物、拟制作计划和提示词、按确认的范围调度节点。编剧、出图和审片由对应岗位完成，交付由你批准。")
    if waiting is None and re.fullmatch(r"(?:为啥|为什么)(?:还)?(?:要|需要|检查|设置)预算|预算是什么意思", text):
        return "meta", message, clarification("全渠道预算和文本单次费用上限已取消。云端模型按服务商实际用量计费，重分析和付费派活仍会给你确认卡。")
    if _REJECT.fullmatch(text):
        return "clarification-reply", message, clarification("那就换个方向。可以从这三项里选，也可以直接说你想要的结果。",
                                                              {"kind": "direction"}, options=True)
    if _DEFAULT.fullmatch(text):
        if waiting and waiting["kind"] == "theme":
            return "clarification-reply", "主题：一个普通人的小选择", None
        if waiting and waiting["kind"] == "count":
            return "clarification-reply", message, clarification("我建议先保持剧本场次，按你给的数字调整分镜数。点对应选项就能继续。",
                                                                  waiting, options=True)
        return "clarification-reply", "查看本集进度", None
    if _EXPLAIN.fullmatch(text):
        if waiting:
            explanation = {"count": "镜头是一次取景，场次是剧本的一段。同一场可以拆成多个镜头。",
                           "theme": "我在等这条片子的主题。给我一个词也行。",
                           "target": "我在等你指定要处理的产物或镜头。可以用 @ 直接点画布上的节点。",
                           "direction": "我可以先查进度、打开节点，或者拟一份新片计划。"}[waiting["kind"]]
            return "clarification-reply", message, clarification(explanation, waiting, options=True)
        if pending:
            return "clarification-reply", message, clarification("目前还有待确认的卡片。展开它可以看到影响范围和费用，再决定是否执行。")
        return "clarification-reply", message, clarification("你想问当前这集的进度，还是我刚才提到的某一步？",
                                                              {"kind": "direction"}, options=True)
    if waiting and waiting["kind"] == "count":
        if re.fullmatch(r"镜头(?:数|数量)?|镜|分镜", text):
            return "clarification-reply", f"改成 {waiting['value']} 镜", None
        if re.fullmatch(r"场次(?:数|数量)?|场次数|场|剧本场次", text):
            return "clarification-reply", f"场次改成 {waiting['value']} 场", None
    if waiting and waiting["kind"] == "theme" and text.startswith(("主题", "题材", "议题")):
        return "clarification-reply", message, None
    return None, _GREETING_PREFIX.sub("", message.strip(), count=1), None


def vary_clarification(reply: dict, previous: dict | None) -> dict:
    expectation = reply.get("awaiting")
    if expectation and expectation == previous and not reply.get("choices"):
        wording = {"count": "为了让计划改到正确的位置，选一下你指的是镜头还是场次。",
                   "theme": "可以从下面这几个方向选一个，再按你的想法细化。",
                   "target": "可以先打开节点核对产物，或者查看本集状态来确定要处理的范围。",
                   "direction": "可以先选一个具体起点，再告诉我哪里需要调整。"}[expectation["kind"]]
        return {**reply, "reply": wording, "choices": choices(expectation), "modelSuggested": False}
    return reply
