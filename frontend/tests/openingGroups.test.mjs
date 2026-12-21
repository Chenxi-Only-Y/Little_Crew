import assert from "node:assert/strict";
import test from "node:test";
import { openingGroups } from "../src/features/canvas/openingGroups.ts";

const hood = { basis: "opening", key: "hood", subject: "林夏", category: "costume",
  verdict: "mismatch", severity: "major", expected: "放下帽兜", targetNodeId: "a" };
const pair = (...findings) => ({ visual: { mode: "frames", status: "revise", findings } });
const other = { ...hood, targetNodeId: "b" };

test("同一首帧多次出现只计一次，跨组保留原报告定位", () => {
  const pairs = [pair(hood, hood), {}, { ...pair(other), openingOnly: true }];
  const [group] = openingGroups(pairs);
  assert.deepEqual(group.map(x => [x.pairIndex, x.findingIndex]), [[0, 1], [2, 0]]);
  assert.equal(openingGroups([pairs[0]]).length, 0);
});

test("不同人物、不同约束或不确定意见不合并", () => {
  for (const difference of [{ subject: "陈晨" }, { expected: "戴上帽兜" }, { key: "hands" },
    { category: "action" }, { verdict: "unknown" }, { severity: "minor" }, { basis: undefined },
    { targetNodeId: undefined }]) {
    assert.deepEqual(openingGroups([pair(hood, { ...other, ...difference })]), []);
  }
});

test("视频与已通过的记录不参与合并", () => {
  for (const patch of [{ mode: "clips" }, { status: "pass" }, { status: "unverified" }]) {
    const record = pair(other);
    Object.assign(record.visual, patch);
    assert.deepEqual(openingGroups([pair(hood), record]), []);
  }
});
