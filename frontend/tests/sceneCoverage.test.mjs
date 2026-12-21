import assert from "node:assert/strict";
import test from "node:test";
import { beatNotes, sceneSections, sequenceNotes, viewNotes } from "../src/features/inspector/sceneCoverage.ts";

const frame = { sceneId: "S01", cameraAngle: "eye_level", cameraMovement: "static", shotSize: "medium",
  description: "周坐在候车室里", characters: ["周"], durationSec: 4.5 };
const repeated = (extra = {}) => [frame, { ...frame, ...extra }, frame];
const section = shots => sceneSections(shots, {}).get(0);

test("镜头组只统计连续段，跨场呼应随删镜更新", () => {
  const shot = (shotGroup, visualMotif, durationSec, sceneId) => ({
    durationSec, sceneId, direction: { sceneView: { shotGroup, visualMotif } },
  });
  const shots = [shot("靠近", "依偎", 5, "S1"), shot("靠近", "", 2, "S1"),
    shot("车内", "依偎", 3, "S2"), shot("靠近", "依偎", 3, "S3")];
  const notes = sequenceNotes(shots);
  assert.deepEqual(notes[0], { group: "靠近", count: 2, seconds: 7, echo: "依偎" });
  assert.equal(notes[1].group, "");
  assert.equal(notes[2].echo, "呼应第 1 镜 · 依偎");
  assert.equal(notes[3].echo, "呼应第 3 镜 · 依偎");
  assert.equal(notes[3].count, 1);
  assert.equal(sequenceNotes(shots.slice(1))[1].echo, "依偎");
  assert.deepEqual(viewNotes({ direction: { endContact: ["苏白粥", "洛野", "额角贴着", "右肩"] } }),
    [["镜末接触", "苏白粥额角贴着洛野的右肩"]]);
});

test("日常接触、表情和原文摘句随镜头展示", () => {
  const cue = { interaction: ["苏白粥", "洛野", "右肩", "放低肩膀"], acting: ["洛野", "嘴角放松"] };
  assert.equal(beatNotes(cue), "苏白粥 → 洛野（右肩） · 放低肩膀 · 洛野 嘴角放松");
  assert.equal(beatNotes({ interaction: ["洛野", "洛野", "右肩", "放低肩膀"] }), "");
  const design = { S01: { subtext: "陪伴使人安心", sourceExcerpts: ["靠在了洛野的肩膀上"] } };
  assert.deepEqual(sceneSections([frame], design).get(0).adaptation,
    ["原文「靠在了洛野的肩膀上」", "潜台词 · 陪伴使人安心"]);
});

test("分镜详情按时间段展示换焦与跟拍，不给旧镜头补虚构信息", () => {
  assert.equal(beatNotes({ phase: "react", look: ["林", "away"], focus: ["信", "周"] }),
    "反应 · 林移开视线 · 换焦 信 → 周");
  assert.equal(beatNotes({ track: ["林", "周"], speed: "snap", tempo: "burst", keyAction: true }),
    "跟拍 林 → 周 · 快速起落 · 短促爆发");
  assert.equal(beatNotes({ phase: "extra", focus: ["信"], speed: "__proto__", tempo: "slow" }), "");
});

test("站位、攻守和表演变化都能区分镜头", () => {
  const stage = { marks: [{ who: "周", depth: "far", side: "right", level: "low" }],
    duel: ["林", "周"], space: "depth", axis: "match", travel: ["周", "left"] };
  assert.deepEqual(viewNotes({direction: { stage, actionIntent: "evade" }}), [
    ["开场站位", "周 右后景 低位"], ["空间调度", "纵深构图 · 沿轴 · 周向画左移动"],
    ["动作关系", "林主动，周应对 · 错开未碰"],
  ]);
  assert.deepEqual(section(repeated({direction: {stage}})).repeats, []);
  const beat = { startSec: 0, endSec: 1, action: "抬头" };
  const staged = extra => ({...frame, direction: {beats: [{...beat, ...extra}]}});
  assert.deepEqual(section([staged({}), staged({look: ["周", "away"]}), staged({})]).repeats, []);
});

test("相邻重复只报一次，不改原镜，编辑后重新判断", () => {
  const shots = repeated().concat(frame);
  const original = structuredClone(shots);
  const plans = { S01: { sceneArc: "等待 → 察觉", strategy: "performance" } };
  assert.deepEqual(sceneSections(shots, plans).get(0), { id: "S01", count: 4, seconds: 18,
    focus: "", arc: "等待 → 察觉", strategy: "人物反应", repeats: [{ start: 1, end: 4 }] });
  assert.deepEqual(shots, original);
  shots[1].description = "周的嘴角微动";
  assert.deepEqual(section(shots).repeats, []);
});

test("相同场号再次出现、缺失场号或跳时都重置比较", () => {
  const sections = sceneSections(repeated({ sceneId: "S02" }));
  assert.deepEqual([...sections.keys()], [0, 1, 2]);
  assert.equal(sections.get(2).count, 1);
  assert.deepEqual(section(repeated({ sceneId: "" })).repeats, []);
  assert.deepEqual(section(repeated({ direction: { continuesPrevious: false } })).repeats, []);
});

test("表演、台词、画外音、接戏事实、视点和镜头调度有变化时不提示", () => {
  for (const direction of [{ beats: [{ action: "抬眼" }] }, { beats: [{ line: "再等等" }] },
    { beats: [{ sound: "列车进站" }] }, { endFacts: [{ pose: "起身" }] }, { cutReason: "周移开视线" },
    { pitch: "high_angle" }, { sceneView: { observer: "林" } }, { sceneView: { reveal: "空座" } },
    { sceneView: { blockingChange: "周走到前景" } }]) {
    assert.deepEqual(section(repeated({ direction })).repeats, []);
  }
  for (const extra of [{ cameraAngle: "low_angle" }, { shotSize: "close" }, { cameraMovement: "follow" },
    { lensMm: 85 }, { description: "" }]) assert.deepEqual(section(repeated(extra)).repeats, []);
});

test("主动停留、长镜、锁镜与构图呼应均不打扰", () => {
  for (const extra of [{ locked: true }, { special: "long_take" }, { cameraMovement: "long_take" },
    { transition: "match_cut" }, { direction: { sceneView: { authored: true } } },
    ...["symmetry", "hold", "echo"].map(compositionIntent => ({ direction: { sceneView: { compositionIntent } } }))]) {
    assert.deepEqual(section(repeated(extra)).repeats, []);
  }
});

test("摄影观察者和画面人物的视线分别显示", () => {
  assert.deepEqual(viewNotes({ direction: { sceneView: { observer: "林", reveal: "周抬眼" },
    eyeline: { character: "周", target: "林", visibility: "out" } } }),
    [["观察者", "林"], ["视线", "周 → 林（画外）"], ["新信息", "周抬眼"]]);
  assert.deepEqual(viewNotes(frame), []);
});
