import assert from "node:assert/strict";
import test from "node:test";
import { handoffChanges } from "../src/features/canvas/handoffChanges.ts";

const edges = [
  { from: "script", to: "board" }, { from: "board", to: "video" },
  { from: "image", to: "video" }, { from: "video", to: "review" },
];
const ready = (contentHash, ...parents) => ({
  contentHash, status: "ready", handoff: { mode: "execute", inputs: parents.map(nodeId => ({ nodeId })) },
});
const saved = {
  script: ready("v1"), board: ready("v2", "script"), video: ready("v3", "board"),
  image: ready("v4"), review: ready("v5", "video"),
};
test("changed script invalidates only the consumed path", () => {
  assert.deepEqual([...handoffChanges(edges, saved, { script: ready("v6") })], ["board", "video", "review"]);
  assert.equal(handoffChanges(edges, saved, { image: ready("other") }).size, 0);
});
test("cache metadata and identical verified output do not invalidate dependents", () => {
  assert.equal(handoffChanges(edges, saved, { script: { ...saved.script, value: { createdAt: 33 } } }).size, 0);
  assert.equal(handoffChanges(edges, saved, { script: ready("v7"), board: saved.board }).size, 0);
});
test("fixed revisions stop propagation and old results without a trace fall back to canvas edges", () => {
  const pinned = { ...saved, video: { ...saved.video, handoff: { mode: "revision", inputs: [] } } };
  assert.deepEqual([...handoffChanges(edges, pinned, { script: ready("v8") })], ["board"]);
  const legacy = { ...saved, video: { status: "ready" } };
  assert.deepEqual([...handoffChanges(edges, legacy, { image: ready("other") })], ["video", "review"]);
});
