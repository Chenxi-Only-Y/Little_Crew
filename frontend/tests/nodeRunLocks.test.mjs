import assert from "node:assert/strict";
import test from "node:test";
import { nodeRunLocks } from "../src/features/canvas/nodeRunLocks.ts";

const edges = [
  { from: "script", to: "character" }, { from: "script", to: "scene" },
  { from: "character", to: "portrait" }, { from: "scene", to: "setting" },
];
const reuse = target => ({ target, reuseInputs: true });

test("only writers and dependent work conflict, even during submission", () => {
  for (const locks of [
    nodeRunLocks(edges, new Set(), {}, {}, [reuse("character")]),
    nodeRunLocks(edges, new Set(), { character: "legacy-run" }, {}, []),
  ]) {
    assert.equal(locks.blocked(reuse("scene")), false);
    assert.equal(locks.blocked({ target: "scene" }), true);
    for (const target of ["script", "character", "portrait"]) assert.equal(locks.blocked(reuse(target)), true);
    assert.equal(locks.blocked({}), true);
    assert.equal(locks.blocked({ target: "scene", downstream: true }), true);
  }
});

test("submitted locks survive input changes and allow a shared immutable source", () => {
  const scope = { target: "portrait", reads: ["script"], writes: ["portrait", "character"] };
  const locks = nodeRunLocks(edges.slice(1), new Set(["script"]), { portrait: "one" }, { one: scope }, []);
  assert.equal(locks.blocked({ target: "setting" }), false);
  assert.equal(locks.blocked(reuse("character")), true);
  assert.equal(locks.blocked(reuse("script")), true);
  assert.equal(locks.blocked({ target: "setting", repairFrameNodeId: "foo" }), true);
  assert.equal(nodeRunLocks(edges, new Set(), {}, {}, [{}]).blocked(reuse("setting")), true);
});

test("batch submission protects every selected branch and leaves unrelated work available", () => {
  const batch = { onlyTargets: ["portrait", "character"] };
  const locks = nodeRunLocks(edges, new Set(["script"]), {}, {}, [batch]);
  assert.equal(locks.blocked({ onlyTargets: ["setting"] }), false);
  assert.equal(locks.blocked({ target: "script" }), true);
  assert.equal(locks.blocked({ onlyTargets: ["scene", "portrait"] }), true);
  assert.equal(locks.blocked(reuse("character")), true);
  assert.equal(locks.blocked({}), true);
});
