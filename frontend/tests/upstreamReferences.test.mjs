import assert from "node:assert/strict";
import test from "node:test";
import { activeConnections, upstreamReferences } from "../src/features/canvas/engineLinks.ts";

const items = [
  { id: "scene", status: "ready", title: "长椅", media: { image: "/set.png" } },
  { id: "frame", status: "ready", title: "靠肩", media: { image: "/frame.png" } },
  { id: "list", status: "ready", title: "镜头表", workflowCard: { metric: "6 镜" } },
];
const edges = [
  { from: "scene", to: "frame", label: "scene.image" },
  { from: "scene", to: "video", label: "scene.image" },
  { from: "list", to: "video", label: "shot.list" },
  { from: "frame", to: "video", label: "shot.image" },
];

test("imported voice and score are direct outputs, the master still consumes linked clips", () => {
  const nodes = new Map(["shot.voice", "shot.music", "episode.master"].map(artifact => [artifact, { artifact }]));
  const edits = Object.fromEntries([...nodes.keys()].map(id => [id, { referenceAudio: "local.wav" }]));
  const links = [...nodes.keys()].map(to => ({ from: "x", to }));
  assert.deepEqual([...activeConnections(links, edits, nodes, "cloud:")], [links[2]]);
});
function refs(edit = {}, links = edges, rows = items, running = new Set()) {
  const nodes = new Map([["video", { artifact: "shot.video", engine: "video", params: {} }]]);
  const active = activeConnections(links, { video: edit }, nodes, "cloud:");
  return upstreamReferences({ items: rows, edges: links.map(edge => ({ ...edge, inactive: !active.has(edge) })) }, "video", running);
}

test("reference strip follows first-frame priority, manual mode, overrides and disconnection", () => {
  const names = (...args) => refs(...args).map(row => row.title);
  assert.deepEqual(names(), ["镜头表", "靠肩"]);
  assert.deepEqual(names({ inputMode: "manual" }), []);
  assert.deepEqual(names({ videoInput: "text" }), ["镜头表"]);
  assert.deepEqual(names({ referenceImages: ["local.png"] }), ["镜头表"]);
  assert.deepEqual(names({ referenceVideo: "clip", adoptReference: true }), []);
  assert.deepEqual(names({}, edges.slice(0, -1)), ["长椅", "镜头表"]);
  assert.deepEqual(names({}, []), []);
  assert.deepEqual(names(), ["镜头表", "靠肩"]);
});

test("no stale image while running, waiting, failed or due for refresh, then show the new live output", () => {
  const withFrame = (patch, running) => refs({}, edges, [items[2], { ...items[1], ...patch }], running)[1];
  for (const [patch, running, label] of [
    [{}, new Set(["frame"]), "生成中"], [{ versionBadge: "待更新" }, undefined, "待更新"],
    [{ status: "waiting" }, undefined, "待执行"], [{ status: "failed" }, undefined, "需处理"],
  ]) {
    const row = withFrame(patch, running);
    assert.equal(row.pending, label);
    assert.equal(row.image, undefined);
  }
  assert.equal(withFrame({ media: { image: "/new.png" } }).image, "/new.png");
  assert.equal(withFrame({ workflowCard: { issue: "重跑失败" } }).subtitle, "沿用上次产物");
});

test("reference cards use source identity, include text, video and audio, and ignore unrelated links", () => {
  const items = [
    { id: "a", title: "素材", status: "ready", workflowAudio: "/voice.wav" },
    { id: "b", title: "素材", status: "ready", media: { video: "/shot.mp4" } },
    { id: "c", title: "原文", status: "ready", document: "夜风吹过。" },
  ];
  const edges = ["c", "a", "b", "b", "missing"].map(from => ({ from, to: "cut" }));
  const rows = upstreamReferences({ items, edges }, "cut", new Set());
  assert.deepEqual(rows.map(r => [r.id, r.kind]), [["c", "文本"], ["a", "音频"], ["b", "视频"]]);
  assert.equal(rows[0].subtitle, "夜风吹过。");
  assert.deepEqual(upstreamReferences({ items, edges }, "other", new Set()), []);
});
