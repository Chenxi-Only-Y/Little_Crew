import test from "node:test";
import assert from "node:assert/strict";
import { libraryIndex, familyOf } from "../src/features/canvas/assetCollection.ts";

test("同名不同资产保持独立，版本按序排列", () => {
  const items = [1, 3, 2].map(revision => ({ id: "file-" + revision, revision, familyId: "room", kind: "image", title: "车站" }));
  const other = { id: "unrelated", title: "车站", kind: "image" };
  const { families } = libraryIndex([...items, other], []);
  assert.deepEqual(families.get("room").map(x => x.revision), [3, 2, 1]);
  assert.equal(families.get(familyOf(other)).length, 1);
});

test("跨集图像、角色、音轨和直连镜头引用按节点去重，手动输入排除旧连线", () => {
  const name = "a".repeat(32) + ".png", audio = "b".repeat(32) + ".wav";
  const assets = [{ id: "p", kind: "image", url: "/v1/workflow-media/" + name },
    { id: "sound", kind: "audio", url: "/v1/workflow-media/" + audio }];
  const draft = {
    plan: { nodes: ["in","out","manual"].map(id => ({id, title:id})),
      edges: [{from:"in",to:"out"}, {from:"in",to:"manual"}] },
    results: {in:{value:{image:assets[0].url}}},
    edits: {out:{referenceImages:[name],seriesReferenceIds:["actor"]},manual:{inputMode:"manual",referenceAudio:audio}},
  };
  const {uses} = libraryIndex(assets, [{episode:"E02",draft}]);
  assert.deepEqual(uses.get("p").map(u=>u.id), ["out"]);
  assert.equal(uses.get("actor")[0].episode, "E02");
  assert.equal(uses.get("sound")[0].id, "manual");
});
