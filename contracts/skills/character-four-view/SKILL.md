---
name: character-four-view
description: 从已确定的成年角色定妆卡编译纯白底四视图的完整英文生图提示词，校验光学、穿法与版式，并在出图后辅助人工验收。
---

# 四视图提示词与验收

读取 [固定词块与自定义骨相库](references/blocks.json)。每次只编译一人一张。推荐 GPT Image 2.5 Sunburst、2K、16:9，沿用用户选择的可用通道。无参考用文生图，有参考默认仅取审美，已确认身份或明确同一人时必须绑定该图做图生图。禁止缺图降级。

依次取 MEDIUM，含数字年龄性别题材身份的英文选角句，BEAUTY_FLOOR，单个性别块，单个 FACE 预设或按 contour、eyes、nose、lips 各取一句组成 Facial architecture，具体瞳色和 EYE_LUSTRE，CONTRAST，PROFILE，60–120 词确定造型，WARDROBE_LOCK，MATERIAL_FINISH，SKIN（末句替换为明确肤色），MAKEUP（东亚男用专用块），OPTICS，WHITE_LIGHT，WHITE_SHEET，NEGATIVE。默认 CLEAN 并以 BACKLIGHT_GUARD 收尾。仅明确要求增强梦幻光晕且未排除逆光时用 DREAM 成套光学，去掉末尾防逆光块。

提交前核对固定词块连贯、英文正文 850–1100 词、无标签，核对造型无冲突或备选，核对同批同性别至少三项骨相和两轴造型不同（统一制服除外），核对数字年龄和身份职业，核对穿法锁定和光学分支。失败只修文本。保留完整提示词记录。

出图后检查左侧约 40% 正脸近景及右侧等高正面、面向画面左侧的 90 度侧面、背面，检查白边、发顶、鞋底、脚线、服装覆盖关系、手指、瞳色和标记，比较同批辨识度、肤质、光晕及神态。交用户确认后再定版，不自动重抽或继续制作。
