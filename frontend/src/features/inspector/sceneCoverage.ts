type Row = Record<string, unknown>;
const row = (value: unknown): Row => value && typeof value === "object" ? value as Row : {};
const text = (value: unknown) => typeof value === "string" ? value.trim() : "";
const strategies = new Map([
  ["exchange", "人物关系"], ["performance", "人物反应"], ["space", "空间变化"], ["action", "动作与位置"],
]);
const intentions = new Map([["hold", "停留"], ["echo", "构图呼应"], ["symmetry", "对称构图"]]);

const label = (value: unknown, choices: Record<string, string>) =>
  Object.hasOwn(choices, text(value)) ? choices[text(value)] : "";
const side = { left: "左", center: "中", right: "右" };
function pair(value: unknown): string[] {
  return Array.isArray(value) && value.length === 2 && value.every(v => text(v)) ? value.map(text) : [];
}

export function beatNotes(beat: Row) {
  const [who, target] = pair(beat.look);
  const [near, far] = pair(beat.focus);
  const [first, last] = pair(beat.track);
  const [actor, expression] = pair(beat.acting);
  const contact = Array.isArray(beat.interaction) && beat.interaction.length === 4
    ? beat.interaction.map(text) : [];
  return [
    label(beat.phase, { trigger: "触发", prepare: "预备", commit: "执行", react: "反应", settle: "余势" }),
    who && (target === "away" ? who + "移开视线" : who + "看向" + target),
    near && "换焦 " + near + " → " + far,
    first && "跟拍 " + first + " → " + last,
    contact.length && contact.every(Boolean) && contact[0] !== contact[1] &&
      `${contact[0]} → ${contact[1]}（${contact[2]}） · ${contact[3]}`,
    actor && actor + " " + expression,
    label(beat.speed, { ease_in: "运镜加速", ease_out: "运镜减速", even: "匀速运镜", snap: "快速起落" }),
    beat.keyAction === true && label(beat.tempo, { burst: "短促爆发", slow: "慢动作", pause: "短暂停顿" }),
  ].filter(Boolean).join(" · ");
}

function stagingNotes(direction: Row) {
  const stage = row(direction.stage);
  const marks = Array.isArray(stage.marks) ? stage.marks.map(item => {
    const m = row(item);
    const position = label(m.side, side) + label(m.depth, { near: "前景", mid: "中景", far: "后景" });
    return text(m.who) && position && [text(m.who), position,
      label(m.facing, { left: "朝左", right: "朝右", front: "面向镜头", back: "背向镜头" }),
      label(m.level, { high: "高位", low: "低位" })].filter(Boolean).join(" ");
  }).filter(Boolean) : [];
  const [lead, reply] = pair(stage.duel);
  const [actor, travel] = pair(stage.travel);
  return [
    ["开场站位", [...marks, label(stage.distance, { near: "贴近", reach: "一臂之隔", far: "远隔" })].filter(Boolean).join(" · ")],
    ["空间调度", [
      label(stage.space, { negative: "留白", frame: "框中框", occlusion: "前景遮挡", depth: "纵深构图" }),
      label(stage.axis, { match: "沿轴", reverse: "反打", reset: "重建轴线" }),
      actor && label(travel, side) && actor + "向画" + label(travel, side) + "移动",
    ].filter(Boolean).join(" · ")],
    ["动作关系", [
      lead && lead + "主动，" + reply + "应对",
      label(direction.actionIntent, { contact: "相碰后分开", evade: "错开未碰", stop: "主动收住",
        bind: "持续相抵", chase: "追逐", dance: "舞蹈" }),
    ].filter(Boolean).join(" · ")],
  ];
}

function contact(value: unknown) {
  if (!Array.isArray(value) || value.length !== 4 || !value.every(v => text(v))) return "";
  const [who, other, gesture, point] = value.map(text);
  return who === other ? "" : who + gesture + other + "的" + point;
}

// Only adjacent shots form a group. Motifs can return after a scene change.
export function sequenceNotes(shots: Row[]) {
  const seen = new Map<string, number>();
  let last = "", start = 0;
  const result: { group: string; count: number; seconds: number; echo: string }[] = [];
  shots.forEach((shot, index) => {
    const view = row(row(shot.direction).sceneView);
    const title = text(view.shotGroup);
    const motif = text(view.visualMotif);
    const previous = seen.get(motif);
    if (motif) seen.set(motif, index + 1);
    const group = title && title === last ? "" : title;
    if (group) start = index;
    last = title;
    result.push({ group, count: 0, seconds: 0,
      echo: previous ? `呼应第 ${previous} 镜 · ${motif}` : motif });
    if (title) {
      result[start].count++;
      result[start].seconds += typeof shot.durationSec === "number" ? shot.durationSec : NaN;
    }
  });
  return result;
}

export function viewNotes(shot: Row) {
  const direction = row(shot.direction);
  const view = row(direction.sceneView);
  const gaze = row(direction.eyeline);
  return [
    ["观察者", text(view.observer)],
    ["开场接触", contact(direction.startContact)],
    ["镜末接触", contact(direction.endContact)],
    ...stagingNotes(direction),
    ["视线", [text(gaze.character), text(gaze.target)].filter(Boolean).join(" → ") +
      (gaze.visibility === "out" && text(gaze.target) ? "（画外）" : "")],
    ["新信息", text(view.reveal)],
    ["站位变化", text(view.blockingChange)],
    ["接戏保留", text(view.keep)],
    ["构图", view.authored ? "沿用指定机位或运镜" : intentions.get(text(view.compositionIntent))],
  ].filter(([, value]) => value);
}

// Require positive evidence of repetition. An unannotated or merely level shot is not a defect.
function repeatKey(shot: Row) {
  const d = row(shot.direction);
  const v = row(d.sceneView);
  if (shot.locked || d.locked || v.authored || intentions.has(text(v.compositionIntent)) ||
      d.continuesPrevious === false || shot.special === "long_take" || shot.cameraMovement === "long_take" ||
      shot.transition === "match_cut" || !text(shot.cameraMovement) || !text(shot.shotSize) || !text(shot.cameraAngle)) return "";
  const description = text(shot.description).replace(/[\s。]+$/u, "");
  if (!description) return "";
  const beats = Array.isArray(d.beats) ? d.beats.map(item => {
    const b = row(item);
    return [b.startSec, b.endSec, b.speaker, b.line, b.action, b.sound, b.keyAction, beatNotes(b)];
  }) : [];
  return JSON.stringify([shot.shotSize, shot.cameraAngle, d.pitch, shot.angleDeg, shot.lensMm,
    shot.cameraMovement, shot.cameraRecipe, shot.special, shot.characters, shot.action, description,
    shot.lighting, shot.colorPreset, d.eyeline, d.formation, d.startState, d.endState, d.startFacts, d.endFacts,
    d.startHoldings, d.endHoldings, d.cutReason, stagingNotes(d), v.observer, v.reveal, v.blockingChange, v.keep, beats]);
}

export type SceneSection = {
  id: string; count: number; seconds: number | null; strategy: string; focus: string; arc: string;
  adaptation?: string[];
  repeats: { start: number; end: number }[];
};

// Recompute from displayed rows after an edit, including old boards with no sceneDesign.
export function sceneSections(shots: Row[], designs: unknown) {
  const result = new Map<number, SceneSection>();
  let section: SceneSection | undefined;
  let last = "", start = 0;
  shots.forEach((shot, index) => {
    const id = text(shot.sceneId);
    if (!id) { section = undefined; return; }
    if (id !== section?.id) {
      const plan = row(row(designs)[id]);
      section = { id, count: 0, seconds: 0, strategy: strategies.get(text(plan.strategy)) || "",
        focus: text(plan.focus), arc: text(plan.sceneArc), repeats: [] };
      const quotes = Array.isArray(plan.sourceExcerpts) ? plan.sourceExcerpts.map(text).filter(Boolean) : [];
      const notes = [quotes.length ? "原文「" + quotes.join("」「") + "」" : "",
        text(plan.relationship) && "人物关系 · " + text(plan.relationship),
        text(plan.subtext) && "潜台词 · " + text(plan.subtext)].filter(Boolean);
      if (notes.length) section.adaptation = notes;
      result.set(index, section);
      last = "";
    }
    section.count++;
    section.seconds = section.seconds !== null && typeof shot.durationSec === "number" && Number.isFinite(shot.durationSec)
      ? section.seconds + shot.durationSec : null;
    const key = repeatKey(shot);
    if (!key || key !== last) start = index;
    else if (index - start === 2) section.repeats.push({ start: start + 1, end: index + 1 });
    else if (index - start > 2) section.repeats[section.repeats.length - 1].end = index + 1;
    last = key;
  });
  return result;
}
