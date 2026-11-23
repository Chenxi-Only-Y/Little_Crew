import type { Board, BoardItem } from "../../shared/workspace";
import { roles } from "../../features/crew/roles";

export const demoMedia = "/demo/";

const screenwriter = roles.find(role => role.id === "screenwriter")!;
const sceneDesigner = roles.find(role => role.id === "scene_designer")!;
const storyboard = roles.find(role => role.id === "storyboard_artist")!;
const review = roles.find(role => role.id === "review_board")!;

const crew: BoardItem[] = [screenwriter, sceneDesigner, storyboard, review].map((role, index) => ({
  id: `crew:${role.id}`, roleId: role.id, title: role.title, label: role.department,
  kind: "crew", status: "ready", position: { x: 34 + index * 200, y: 32 }, description: role.summary,
}));

export const demoBoards: Board[] = [
  {
    id: "demo-last-train", title: "最后一班", code: "E01", example: true,
    items: [...crew,
      { id: "scene:station", kind: "scene", ownerId: "crew:scene_designer", title: "末班车站台", label: "场次 01 · 场景参考",
        status: "ready", position: { x: 34, y: 168 }, media: { image: demoMedia + "scene-1.jpg", alt: "地下站台空间参考" },
        description: "站台安全线、顶灯和隧道定义了等车的空间。", facts: [{ name: "产物类型", value: "空间视图" }, { name: "场次", value: "S01" }] },
      { id: "shot:01", kind: "shot", ownerId: "crew:storyboard_artist", title: "走进候车区", label: "01 · 首帧", status: "ready", position: { x: 425, y: 173 },
        media: { image: demoMedia + "shot-01.jpg", alt: "走进候车区" }, description: "人物走入冷光下的候车区，建立空间气氛。" },
      { id: "shot:02", kind: "shot", ownerId: "crew:storyboard_artist", title: "空旷的通道", label: "02 · 首帧", status: "ready", position: { x: 709, y: 173 },
        media: { image: demoMedia + "shot-02.jpg", alt: "空旷的通道" }, description: "借顶灯和地面的连续反射延长视线。" },
      { id: "scene:platform", kind: "scene", ownerId: "crew:scene_designer", title: "夜里的长椅", label: "场次 02 · 场景参考",
        status: "ready", position: { x: 34, y: 467 }, media: { image: demoMedia + "scene-2.jpg", alt: "夜间长椅空间参考" },
        description: "长椅与暖色路灯勾勒出少女等待的位置。", facts: [{ name: "产物类型", value: "空间视图" }, { name: "场次", value: "S02" }] },
      { id: "shot:03", kind: "shot", ownerId: "crew:storyboard_artist", title: "核对那条消息", label: "03 · 首帧", status: "ready", position: { x: 425, y: 468 },
        media: { image: demoMedia + "shot-04.jpg", alt: "核对那条消息" }, description: "两个人在站台低声交谈。" },
      { id: "film:full", kind: "film", title: "最后一班", label: "成片 · 01:00", status: "ready", position: { x: 709, y: 468 },
        media: { image: demoMedia + "poster.jpg", video: demoMedia + "last-train.mp4", alt: "《最后一班》成片" },
        description: "项目实跑产物。可在画布卡片中直接播放。", facts: [{ name: "交付", value: "MP4" }, { name: "时长", value: "约 60 秒" }] },
    ],
    edges: [
      { from: "crew:screenwriter", to: "crew:scene_designer" },
      { from: "crew:scene_designer", to: "crew:storyboard_artist" },
      { from: "crew:storyboard_artist", to: "crew:review_board" },
      { from: "crew:scene_designer", to: "scene:station" },
      { from: "scene:station", to: "shot:01" }, { from: "shot:01", to: "shot:02" },
      { from: "scene:platform", to: "shot:03" }, { from: "shot:03", to: "film:full" },
    ],
  },
  {
    id: "demo-next-train", title: "最后一班", code: "E02", example: true,
    items: [...crew,
      { id: "scene:second", kind: "scene", ownerId: "crew:scene_designer", title: "站台另一侧", label: "场次 01 · 场景参考", status: "ready", position: { x: 34, y: 168 },
        media: { image: demoMedia + "scene-1.jpg", alt: "站台空间参考" }, description: "地下站台在系列中的跨集参考。" },
      { id: "shot:second", kind: "shot", ownerId: "crew:storyboard_artist", title: "回到站台", label: "01 · 首帧", status: "ready", position: { x: 425, y: 173 },
        media: { image: demoMedia + "next-shot-01.jpg", alt: "第二集首帧" } },
      { id: "film:second", kind: "film", title: "第二集样片", label: "成片", status: "ready", position: { x: 709, y: 173 },
        media: { image: demoMedia + "next-shot-01.jpg", video: demoMedia + "next-train.mp4", alt: "第二集样片" } },
    ],
    edges: [{ from: "crew:screenwriter", to: "crew:scene_designer" }, { from: "crew:scene_designer", to: "crew:storyboard_artist" },
      { from: "scene:second", to: "shot:second" }, { from: "shot:second", to: "film:second" }],
  },
];
