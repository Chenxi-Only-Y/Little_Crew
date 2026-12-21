import assert from "node:assert/strict";
import test from "node:test";
import { activeConnections, comfyMode, cutReference, imageReferenceCount, needsImageReference, redrawCycle, videoSupportsInputs } from "../src/features/canvas/engineLinks.ts";
import { freeTypes } from "../src/features/canvas/engineTasks.ts";

function matchingCut() {
  const nodes = [1, 2].map(n => ({ id: "video" + n, artifact: "shot.video", params: { shotNumber: n },
    shotIdentity: { id: "s" + n, sceneId: "bench" } }));
  const edges = new Set(nodes.map(n => ({ from: "list", to: n.id, label: "shot.list" })));
  const tail = "/v1/workflow-media/" + "d".repeat(32) + ".png";
  const data = {
    list: { status: "ready", contentHash: "abc", executionPlans: [{ shotId: "s1" },
      { shotId: "s2", cut: { previousId: "s1", inherited: ["持物"], conflicts: [], tailCompatible: true } }] },
    video1: { status: "ready", value: { shotId: "s1", sceneId: "bench" }, tailFrame: tail,
      handoff: { decision: "produced", inputs: [{ nodeId: "list", status: "ready", contentHash: "abc" }] } },
  };
  const read = (edit = {}, running = [], allowed = true) =>
    cutReference(nodes[1], edit, nodes, edges, id => data[id], new Set(running), allowed);
  return { nodes, data, read, tail };
}

test("only an active adjacent cut on the same storyboard version offers a frame", () => {
  const { nodes, data, read, tail } = matchingCut();
  assert.equal(read().tail, tail);
  assert.equal(read().canUse, true);
  assert.equal(read({}, ["video1"]).tail, undefined);
  assert.equal(read({}, ["list"]), undefined);
  data.video1.needsUpdate = true;
  assert.equal(read().tail, undefined);
  data.video1.needsUpdate = false;
  data.list.contentHash = "updated";
  assert.equal(read().tail, undefined);
  data.list.contentHash = "abc";
  data.video1.handoff.decision = "needs_revision";
  assert.equal(read().tail, undefined);
  data.video1.handoff.decision = "produced";
  nodes[0].pairedShot = { id: "another" };
  assert.equal(read().tail, undefined);
});

test("only conflicting visible observations suppress tail reuse", () => {
  const { data, read } = matchingCut();
  data.list.executionPlans[1].cut.expected = { 林: { hand: "left", support: "seat" } };
  data.video1.handoff.motion = { observedEnd: { 许: { hand: "right" }, 林: { support: "seat" } } };
  assert.equal(read().canUse, true);
  data.video1.handoff.motion.observedEnd.林 = { hand: "right", support: "floor" };
  assert.equal(read().tail, undefined);
  assert.equal(read().mismatches.length, 2);
});

test("manual media, text mode and reference motion take precedence over a cut", () => {
  const { read, tail, data } = matchingCut();
  assert.equal(read({ inputMode: "manual" }), undefined);
  assert.equal(read({ mediaRevision: "pin" }), undefined);
  assert.equal(read({}, [], false).canUse, false);
  for (const edit of [{ referenceImages: ["custom"] }, { videoInput: "text" }, { referenceVideo: "clip" },
    { motionReference: {} }, { seriesReferenceIds: ["pinned"] }]) assert.equal(read(edit).canUse, false);
  assert.equal(read({ referenceImages: [tail.split("/").pop()] }).pinned, true);
  data.list.executionPlans[1].cut.conflicts.push("切点换手");
  assert.equal(read().tail, undefined);
});

test("text-only workflow eligibility follows active references, including pinned series assets", () => {
  const photo = { from: "set", to: "frame", label: "scene.image" };
  const script = { from: "draft", to: "frame", label: "script.draft" };
  const edges = [photo, script];
  assert.ok(needsImageReference("frame", {}, edges, new Set(edges)));
  assert.ok(!needsImageReference("frame", {}, edges, new Set([script])));
  assert.ok(!needsImageReference("different", {}, edges, new Set(edges)));
  assert.ok(needsImageReference("frame", { referenceImage: "upload" }, [], new Set()));
  assert.ok(needsImageReference("frame", { seriesReferenceIds: ["id"] }, [], new Set()));
});

test("ComfyUI counts live inputs, preserves layout, and follows the uploaded base", () => {
  const edges = ["character.anchor_set", "scene.image", "shot.list"].map(label => ({ to: "frame", label }));
  const edit = { referenceImages: ["a"], seriesReferenceIds: ["pinned"] };
  const count = imageReferenceCount("frame", edit, edges, new Set(edges.slice(1)));
  assert.equal(count, 3);
  assert.equal(imageReferenceCount("frame", { ...edit, inputMode: "manual" }, edges, new Set(edges)), 2);
  assert.equal(comfyMode(count, "image"), "multi");
  assert.equal(comfyMode(2, "layout"), "layout");
  assert.equal(comfyMode(1, "multi"), "image");
  assert.equal(comfyMode(0, "image"), undefined);
});

const prefix = "registry-video:";
const run = (edit, inputs, type = "video") => {
  const node = freeTypes.find(f => f.id === type);
  const edges = inputs.map(label => ({ from: label, label, to: "end" }));
  const nodes = new Map([["end", { id: "end", engine: type, freeCreation: true, artifact: node.artifact, params: {} }]]);
  return [...activeConnections(edges, { end: edit }, nodes, prefix)].map(edge => edge.label);
};

test("free text has no input port; linked text and uploaded references can be combined", () => {
  assert.deepEqual(freeTypes[0].inputs, []);
  assert.deepEqual(run({ referenceImages: ["img"] }, ["script.draft"], "image"), ["script.draft"]);
  assert.deepEqual(run({ referenceImages: ["img"], adoptReference: true }, ["script.draft"], "image"), []);
});

test("a redraw uses its upstream frame and cannot feed itself or an earlier image", () => {
  const chain = [{from:"x",to:"y",label:"shot.image"}, {from:"y",to:"z",label:"shot.image"}];
  assert.ok(redrawCycle("z", "x", chain));
  assert.ok(redrawCycle("x", "x", chain));
  assert.ok(!redrawCycle("x", "z", chain));
  assert.deepEqual(run({comfyInput:"image"}, ["shot.image"], "image"), ["shot.image"]);
  assert.deepEqual(run({inputMode:"manual"}, ["shot.image"], "image"), []);
});

test("video input priority matches the renderer and restores previous sources", () => {
  const all = ["script.draft", "scene.image", "shot.image", "character.anchor_set"];
  assert.deepEqual(run({}, all), ["script.draft", "shot.image"]);
  assert.deepEqual(run({inputMode:"manual"}, all), []);
  assert.deepEqual(run({videoInput:"text"}, all), ["script.draft"]);
  assert.deepEqual(run({referenceImages:["upload"]}, all), ["script.draft"]);
  assert.deepEqual(run({referenceVideo:"clip",videoModel:prefix+"test"}, all), ["script.draft","shot.image"]);
  assert.deepEqual(run({}, all.filter(a => a !== "shot.image")), ["script.draft","scene.image","character.anchor_set"]);
});

test("smart clip uses an explicit motion cut instead of billing its automatic frame", () => {
  const edges = ["shot.list", "shot.image", "scene.image"].map(label => ({ from: label, to: "clip", label }));
  const nodes = new Map([["clip", { artifact: "shot.video", videoStrategy: { method: "frame" },
    params: { videoModel: prefix + "dual" } }]]);
  const clip = { referenceVideo: "a.mp4", motionReference: { mode: "performance", startMs: 0, endMs: 2400 } };
  assert.deepEqual([...activeConnections(edges, {clip}, nodes, prefix)], [edges[0]]);
  assert.deepEqual([...activeConnections(edges, {}, nodes, prefix)], edges.slice(0, 2));
});

test("video model capabilities match the actual media inputs", () => {
  assert.equal(videoSupportsInputs(["video.t2v"], true, false), false);
  assert.equal(videoSupportsInputs(["video.i2v"], false, false), false);
  assert.equal(videoSupportsInputs(["video.i2v"], true, false), true);
  assert.equal(videoSupportsInputs(["video.r2v"], true, true), false);
  assert.equal(videoSupportsInputs(["video.r2v", "video.i2v"], true, true), true);
});
