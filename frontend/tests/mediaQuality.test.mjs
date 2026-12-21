import assert from "node:assert/strict";
import test from "node:test";
import { qualityIssues, repairPrompt, repairLabel, repairChoices } from "../src/features/canvas/mediaQuality.ts";

test("video repair follows the single approved interval and excludes raw reviewer instructions", () => {
  const report = { model: "fixture", verdict: "reject", motionPolicy: "motion-audit/v2",
    findings: ["换人", "穿模"].map(problem => ({ problem, suggestion: "删除节点", severity: "major", sample: "镜头样本 1.00s" })) };
  const row = { type: "shot.video", status: "ready", mediaRevision: "a".repeat(64), value: { visualReview: report },
    videoGuidance: [{ index: 0, route: "reference" }, { index: 1, route: "retake" }] };
  assert.deepEqual(repairChoices("video", row).map(r => r.pointer.index), [1]);
  assert.deepEqual(repairChoices("video", { ...row, repairAttempt: 1 }), []);
  assert.deepEqual(repairChoices("video", { ...row, videoGuidance: [] }), []);
  const prompt = repairPrompt("保留原声", report, 1, true, "1–2 秒，保持坐姿");
  assert.ok(prompt.includes("保留原声") && !prompt.includes("删除节点"));
  assert.equal(repairPrompt(prompt, report, 1, true, "1–2 秒，保持坐姿"), prompt);
});

test("小导只接收同版本独立复核确认的首帧意见", () => {
  const findings = [0,1].map(i => ({ sample:"待审镜头首帧", severity:"major", problem:"偏差" + i }));
  const visualReview = {model:"primary", verdict:"revise", samples:["待审镜头首帧"], findings, contract:{}};
  const row = {status:"ready",mediaRevision:"a".repeat(64),value:{visualReview}};
  assert.deepEqual(repairChoices("x",row), []);
  const queue = () => frameRepairQueue([{id:"x",artifact:"shot.image"}],{x:row},{x:{vision:true}});
  visualReview.priority = {assessment:{action:"repair",matched:[1]}};
  assert.deepEqual(repairChoices("x",row).map(x=>x.pointer.index),[1]);
  assert.equal(queue().length,0);
  visualReview.priority.assessment.matched = [0,1];
  assert.equal(queue().length,1);
});

const review = { verdict: "revise", model: "reviewer", findings: [{ sample: "镜尾", problem: "变色", suggestion: "保留红帽" }] };
test("小导只提示当前已完成的抽检问题，保留来源和镜头证据", () => {
  const nodes = ["a", "b", "c", "d", "e", "f"].map(id => ({ id, title: id }));
  const ready = { status: "ready", value: { consistencyReview: review } };
  const issues = qualityIssues(nodes, {
    a: ready, b: { ...ready, needsUpdate: true }, c: ready, d: { status: "failed" },
    e: { status: "ready", value: { visualReview: { verdict: "pass" } } },
    f: { status: "ready", value: { visualReview: { verdict: "unverified", error: "缺帧" } } },
  }, new Set(["c"]));
  assert.deepEqual(issues.map(x => x.id), ["a", "f"]);
  assert.equal(issues[0].source, "reviewer");
  assert.equal(issues[0].problem, "镜尾 · 变色");
  assert.equal(issues[1].problem, "缺帧");
});
test("返工草稿保留原有指令和抽检建议", () => {
  assert.match(repairPrompt("沿用画风", review), /^沿用画风\n.*\n镜尾 · 变色，保留红帽$/);
});

import { settingsFor, fraction } from "../src/features/canvas/mediaQuality.ts";
test("复用参数不更改模型、素材、提示正文、审核或绑定", () => {
  const settings = { sourceText: "旧剧本", width: 1280, height: 720, seed: 0, steps: 8,
    videoResolution: "720p", videoModel: "old", audioPolicy: "silent", imageService: "old", referenceVideo: "old",
    vision: false, checkConsistency: false, mediaRevision: "old", styleBinding: {version: 1} };
  assert.deepEqual(settingsFor(settings, "scene.image"), { width: 1280, height: 720, seed: 0, steps: 8 });
  assert.deepEqual(settingsFor(settings, "cover.image"), {});
  assert.deepEqual(settingsFor(settings, "shot.video"), { videoResolution: "720p" });
  assert.deepEqual(settingsFor(settings, "shot.video", true), { videoResolution: "720p", audioPolicy: "silent" });
});
test("模型表现区分零好评和无评价", () => {
  assert.equal(fraction(0, 3), "0 / 3");
  assert.equal(fraction(0, 0), "—");
});

test("只修一条意见时保留原描述和选中项，不夹带其他问题", () => {
  const report = { ...review, findings: [
    { category: "identity", sample: "首帧", problem: "脸型偏圆", suggestion: "沿用定妆图" },
    { category: "scene", sample: "第 3 秒", problem: "窗户消失", suggestion: "补回北窗" },
  ] };
  const draft = repairPrompt("清晨细雨", report, 1);
  assert.match(draft, /清晨细雨/);
  assert.match(draft, /第 3 秒 · 窗户消失，补回北窗/);
  assert.doesNotMatch(draft, /脸型偏圆|定妆图/);
  assert.match(repairPrompt("", report), /脸型偏圆/);
  assert.throws(() => repairPrompt("", report, 2));
  const first = repairPrompt("清晨细雨", report, 0, true);
  const next = repairPrompt(first, report, 1, true);
  assert.equal(next, repairPrompt("清晨细雨", report, 1, true));
});

test("返工后只显示可比的抽检结果", () => {
  const report = { category: "costume", sample: "首帧", status: "same_category" };
  assert.equal(repairLabel(report), "服饰 · 首帧 · 仍有同类问题");
  assert.match(repairLabel({ ...report, status: "unverified" }), /缺少可比/);
  assert.equal(repairLabel({ ...report, status: "sample_pass" }), "服饰 · 首帧 · 本次抽检通过");
});

test("返工选项按报告和原始位置定位，不上传抽检文本", () => {
  const revision = "a".repeat(64);
  const row = { status: "ready", mediaRevision: revision, value: {
    visualReview: { ...review, verdict: "reject" },
    consistencyReview: { ...review, findings: [{ sample: "" }, { ...review.findings[0], category: "costume" }] },
  } };
  const choices = repairChoices("shot2", row);
  assert.deepEqual(choices.map(choice => choice.pointer), [
    { nodeId: "shot2", revision, report: "visualReview", index: 0 },
    { nodeId: "shot2", revision, report: "consistencyReview", index: 1 },
  ]);
  assert.equal(choices[1].category, "服饰");
  assert.equal(choices[1].source, "reviewer");
});

test("已锁定、过期、缺证据或超过两次的产物不显示返工按钮", () => {
  const row = { status: "ready", mediaRevision: "b".repeat(64), value: { visualReview: review } };
  for (const patch of [{ needsUpdate: true }, { lastAttempt: "failed" }, { mediaRevision: "" },
    { status: "failed" }, { repairAttempt: 2 }, { value: { visualReview: { ...review, verdict: "unverified" } } },
    { value: { visualReview: { ...review, verdict: "pass" } } }]) {
    assert.deepEqual(repairChoices("shot", { ...row, ...patch }), []);
  }
  for (const edit of [{ mediaRevision: row.mediaRevision }, { adoptReference: true }, { seriesRevision: "v1" }]) {
    assert.deepEqual(repairChoices("shot", row, edit), []);
  }
  assert.equal(repairChoices("shot", { ...row, repairAttempt: 1 }).length, 1);
});


import { validRegion, frameRepairQueue, repairOutcome } from "../src/features/canvas/mediaQuality.ts";
test("队列只收录当前可核对的首帧，一镜多条意见只排一次", () => {
  const ids = ["ok", "locked", "stale", "busy", "video", "passed", "unverified", "old", "limit", "model", "partial", "adopted"];
  const nodes = ids.map(id => ({ id, title: id, artifact: id === "video" ? "shot.video" : "shot.image" }));
  const row = { status: "ready", mediaRevision: "a".repeat(64), value: { visualReview: {
    ...review, samples: ["镜尾"], findings: [...review.findings, ...review.findings] } } };
  const results = Object.fromEntries(ids.map(id => [id, structuredClone(row)]));
  results.stale.needsUpdate = true;
  results.old.lastAttempt = "failed";
  results.limit.repairAttempt = 2;
  results.passed.value.visualReview.verdict = "pass";
  results.unverified.value.visualReview.verdict = "unverified";
  results.partial.value.visualReview.samplingIssues = ["缺帧"];
  const edits = Object.fromEntries(ids.map(id => [id, { vision: true }]));
  edits.locked.mediaRevision = "a";
  edits.model.visionModel = "new";
  edits.adopted.adoptReference = true;
  assert.deepEqual(frameRepairQueue(nodes, results, edits, new Set(["busy"])), [
    { nodeId: "ok", title: "ok", revision: row.mediaRevision, attempt: 0, count: 2 },
  ]);
});
test("本镜等待复核，二次仍失败则人工处理，缺证据和串镜停止", () => {
  const ticket = { nodeId: "a", revision: "old", count: 2, attempt: 0 };
  const step = { id: "a", repairRevision: "new", repairAttempt: 1,
    repairCheck: { index: "all", report: "visualReview", status: "same_category", count: 2 } };
  const task = { state: "unverified", steps: [step] };
  assert.equal(repairOutcome(ticket, { ...task, state: "paused" }), "wait");
  assert.equal(repairOutcome(ticket, task), "retry");
  for (const invalid of [{ id: "b" }, { repairRevision: "old" }, { repairCheck: undefined }, { repairAttempt: 2 }])
    assert.equal(repairOutcome(ticket, { ...task, steps: [{ ...step, ...invalid }] }), "stop");
  step.repairAttempt = 2;
  assert.equal(repairOutcome({ ...ticket, attempt: 1 }, task), "manual");
  step.repairCheck.status = "sample_pass";
  assert.equal(repairOutcome({ ...ticket, attempt: 1 }, { ...task, state: "verified" }), "pass");
});

test("框选按千分比校验，拒绝过小、越界或覆盖全图的区域", () => {
  assert.equal(validRegion([200, 100, 700, 650]), true);
  for (const box of [null, [0, 0, 19, 700], [0, 0, 1000, 1000], [1.2, 0, 200, 200], [9, 0, 800, 1001]]) {
    assert.equal(validRegion(box), false);
  }
});

test("轻微问题只供手选，证据不足不进入付费返工", () => {
  const nodes = [{ id: "n", title: "镜头", artifact: "shot.image" }];
  for (const severity of ["minor", "uncertain", "major"]) {
    const report = { ...review, samples: ["镜尾"], findings: [{ ...review.findings[0], severity }] };
    const row = { status: "ready", mediaRevision: "a".repeat(64), value: { visualReview: report } };
    assert.equal(frameRepairQueue(nodes, { n: row }, { n: { vision: true } }).length, severity === "major" ? 1 : 0);
    assert.equal(repairChoices("n", row).length, severity === "uncertain" ? 0 : 1);
  }
});
