import catalog from "../../../../contracts/engines.json" with { type: "json" };

export type ProductOption = { id: string; title: string; unavailable?: string };
export type EngineOption = { id: string; title: string; products: ProductOption[] };

// Free creations are explicit manual nodes. The adapters share media storage with their studio equivalents.
export const freeTypes = (Object.keys(catalog.freeCreation) as Array<keyof typeof catalog.freeCreation>)
  .map(id => ({ id, ...catalog.freeCreation[id] }));

export function freeChoices(source?: string) {
  return source === undefined ? freeTypes : freeTypes.filter(type => (type.inputs as string[]).includes(source));
}

// Presentation only. The canvas still supplies the complete, permission-filtered set.
const actions: Record<string, [label: string, detail: string, aliases?: string]> = {
  "script.draft": ["写剧本", "把故事写成场景和对白", "初稿 故事改编"],
  "script.planning": ["检查剧本", "找出情节和对白的问题", "审稿"],
  "script.final": ["剧本定稿", "整理出拍摄用的最终剧本", "改稿"],
  "shot.list": ["做分镜", "列出每个镜头的画面、运镜和时长", "分镜表 拆镜头"],
  "character.sheet": ["设定角色", "写出人物的外貌和性格", "人设 人物小传"],
  "character.anchor_set": ["画角色", "生成人物造型参考图", "角色图 人物图 生图"],
  "scene.library": ["设定场景", "描述每个地点的环境和布局", "场景描述"],
  "scene.image": ["画场景", "生成地点和环境参考图", "背景图 场景图 生图"],
  "prop.image": ["画道具", "生成物品的外观参考图", "道具图 生图"],
  "shot.image": ["画首帧", "生成镜头开始时的画面", "生图 生成图片 分镜图"],
  "shot.video": ["生成视频", "用文字或参考素材制作一个镜头", "做视频 文生视频 图生视频 动画"],
  "shot.voice": ["配音", "把角色对白转成语音", "台词 人声"],
  "shot.music": ["配乐", "制作背景音乐", "BGM"],
  "previs.layouts": ["预演机位", "用 Blender 查看人物站位和运镜", "白模 三维 3D"],
  "episode.master": ["合成视频", "把镜头、声音和字幕合成一集", "剪辑 拼接 OpenFilm 剪映"],
  "cover.image": ["做封面", "为这一集生成封面图", "海报 生图"],
  "continuity.report": ["检查穿帮", "对比同场相邻首帧或视频，检查人物、服饰、道具和场景", "连贯性 接戏"],
  "review.precompose": ["检查素材", "合成前核对镜头和音轨", "缺失"],
  "review.verdict": ["检查成片", "查看审片意见和需要返工的镜头", "审片"],
  "compliance.report": ["检查合规", "查看交付前需要处理的风险", "合规审核"],
  "episode.plan": ["安排拍摄", "规划各场戏的节奏和镜头数量"],
  "production.schedule": ["安排进度", "排出制作顺序和时间", "排期"],
  "art.bible": ["定画风", "统一角色和场景的视觉风格", "风格"],
  "lighting.plan": ["设计灯光", "安排各场景的光线和色调", "布光"],
  "post.plan": ["规划后期", "安排剪辑、声音和字幕"],
};

const sections = [
  ["剧本与分镜", "script.draft", "script.planning", "script.final", "shot.list"],
  ["角色与场景", "character.sheet", "character.anchor_set", "scene.library", "scene.image", "prop.image", "art.bible"],
  ["画面与声音", "previs.layouts", "shot.image", "shot.video", "shot.voice", "shot.music", "cover.image", "episode.master"],
  ["检查与交付", "continuity.report", "review.precompose", "review.verdict", "compliance.report"],
  ["制作安排", "episode.plan", "production.schedule", "lighting.plan", "post.plan"],
];

const common = ["script.draft", "shot.list", "character.anchor_set", "scene.image", "shot.video",
  "shot.image", "shot.voice", "shot.music"];
const next: Record<string, string[]> = {
  "script.draft": ["script.planning", "script.final"],
  "script.planning": ["script.final"],
  "script.final": ["shot.list", "character.sheet", "scene.library", "shot.voice", "episode.plan"],
  "character.sheet": ["character.anchor_set"],
  "scene.library": ["scene.image"],
  "shot.list": ["shot.video", "shot.image", "previs.layouts", "shot.voice", "prop.image"],
  "shot.image": ["shot.video", "continuity.report"],
  "shot.video": ["episode.master", "review.precompose", "continuity.report"],
};

export function matches(option: ProductOption, query: string) {
  return [option.title, option.id, ...(actions[option.id] ?? [])].join(" ")
    .toLowerCase().includes(query.trim().toLowerCase());
}

export function pickerChoices(engines: EngineOption[], query: string, all: boolean, from?: string) {
  const search = query.trim().toLowerCase();
  const items = engines.flatMap(engine => engine.products.map(product => {
    const [label, detail] = actions[product.id] ?? [product.title, ""];
    return { ...product, label, detail, engine: engine.id, category: engine.title };
  }));
  const blank = from === undefined && !search;
  if (search) {
    const results = items.filter(item => matches(item, search) ||
      item.category.includes(search) || item.engine.includes(search));
    return { groups: [{ title: "", items: results }], more: false, blank: false };
  }
  const byId = new Map(items.map(item => [item.id, item]));
  const order = [...(next[from ?? ""] ?? []), ...common, ...byId.keys()];
  const quick = [...new Set(order)].flatMap(id => {
    const item = byId.get(id);
    return item && !item.unavailable ? [item] : [];
  }).slice(0, 5);
  if (!all && quick.length) {
    return { groups: [{ title: "", items: quick }], more: blank || items.length > quick.length, blank: false };
  }
  const groups = sections.map(([title, ...ids]) => ({
    title, items: ids.flatMap(id => {
      const item = byId.get(id);
      byId.delete(id);
      return item ? [item] : [];
    }),
  })).filter(group => group.items.length);
  if (byId.size) groups.push({ title: "其他", items: [...byId.values()] });
  return { groups, more: false, blank };
}
