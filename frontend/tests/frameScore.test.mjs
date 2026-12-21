import test from "node:test";
import assert from "node:assert/strict";
import { reviewLabel } from "../src/features/canvas/engineControls.ts";
import { qualityIssues, repairChoices } from "../src/features/canvas/mediaQuality.ts";

test("评分通过保留原始结论，待复核与跨集问题仍可见", () => {
  const assessment = {action:"keep", rating:{score:92,passed:true}};
  const visualReview = {verdict:"revise", model:"judge", contract:{}, priority:{assessment}, findings:[{problem:"景别偏宽"}]};
  const results = {f:{status:"ready",value:{visualReview},mediaRevision:"a".repeat(64)}};
  const nodes = [{id:"f",title:"首帧"}];
  assert.equal(reviewLabel(visualReview),"加权通过 · 92 分");
  assert.deepEqual(qualityIssues(nodes, results), []);
  assert.deepEqual(repairChoices("f", results.f), []);
  results.f.value.consistencyReview = {verdict:"unverified",model:"continuity"};
  assert.equal(qualityIssues(nodes,results)[0].source, "continuity");
  assessment.action = "inspect";
  assessment.rating = {score:null,passed:false};
  assert.equal(reviewLabel(visualReview),"待复核");
  assert.equal(qualityIssues(nodes,results)[0].source, "judge");
  assert.equal(reviewLabel({verdict:"revise"}),"需返工");
});
