import test from "node:test";
import assert from "node:assert/strict";
import { imageSummary, imageBreakdown, profileConflicts, seasonSummary, seasonBrief, statusText } from "../src/features/canvas/directorSeason.ts";

test("连续制作按生图次数合计，区分待展开、复用、区间与已完成", () => {
  const a = { episode: "E01", low: 9, high: 9, frames: 3, expanded: true, references: { character: 1, scene: 3, prop: 2 } };
  const b = { episode: "E02", low: 3, high: 3, frames: 3, expanded: true, references: {}, reuse: 2 };
  assert.equal(imageSummary([a, b]), "预计生图 12 次");
  assert.equal(imageBreakdown(a), "首帧 3 次 · 角色 1 次 · 场景 3 次 · 道具 2 次");
  assert.equal(imageBreakdown(b), "首帧 3 次 · 可复用 2 个参考节点");
  assert.equal(imageSummary([{...a, expanded: false, low: 7}]), "当前已列生图 7–9 次");
  assert.equal(imageBreakdown({...b, ready: 2, frames: 1, reuse: 0}), "首帧 1 次 · 已完成 2 镜");
});

const episode = (code, fields = {}) => ({ code, progress: {
  ready: 3, total: 3, active: 0, stale: 0, failed: 0, focus: "", ...fields,
} });

test("首帧生成与视觉抽检分开汇报，未抽检也可继续", () => {
  const fields = { framesUsable: true, frameIssue: "未抽检",
    frameMetrics: { strict: 1, usable: 3, total: 3, unreviewed: 2 } };
  const row = episode("E01", fields);
  assert.equal(statusText(row), "首帧已生成 · 2/3 张未抽检");
  assert.match(seasonBrief([row]), /2\/3 张未抽检/);
  assert.equal(statusText(episode("E01", { ...fields, stale: 1, focus: "站台" })), "1 项待更新 · 站台");
  assert.equal(statusText(episode("E01", { frameIssue: "", framesUsable: true })), "首帧已核验");
});

test("空集、运行中、旧版本不算完成，先处理失败", () => {
  const rows = [{ code: "E01" }, episode("E02", { active: 1 }),
    episode("E03", { ready: 2, stale: 1 }), episode("E04", { ready: 1, failed: 1, focus: "镜头表" }),
    episode("E05")];
  const result = seasonSummary(rows);
  assert.equal(result.headline, "5 集 · 1 集就绪 · 1 集运行中 · 1 集有失败");
  assert.match(result.advice, /E04.*镜头表/);
  assert.equal(statusText(rows[0]), "未编排");
  assert.match(seasonBrief(rows), /E03.*待更新/);
});

test("同地点昼夜不报警，结构版本不同列出对应集，摘要不夹带剧本", () => {
  const location = { id: "loc-1", name: "候车室", version: 1 };
  const rows = [episode("E01", { locations: [location], script: "剧本全文" }),
    episode("E02", { locations: [{ ...location, time: "夜" }] })];
  assert.deepEqual(seasonSummary(rows).conflicts, []);
  rows.push(episode("E03", { locations: [{ ...location, version: 2 }] }));
  assert.deepEqual(seasonSummary(rows).conflicts, ["候车室 · E01、E02 用 v1，E03 用 v2"]);
  assert.doesNotMatch(seasonBrief(rows), /剧本全文/);
});

test("中断不能显示完成，错误、改名和地点文本不进入分析指令", () => {
  const rows = [episode("E01", { interrupted: true, locations: [{ id: "loc-1", name: "未信任的地点", version: 1 }] }),
    { code: "E02", error: "未信任的错误" },
    episode("E03", { failed: 1, ready: 2, focus: "未信任的名称", locations: [{ id: "loc-1", name: "位置", version: 2 }] })];
  assert.match(seasonSummary(rows).headline, /0 集就绪/);
  assert.match(seasonSummary(rows).advice, /E01.*中断/);
  assert.doesNotMatch(seasonBrief(rows), /未信任/);
});

test("跨集声线与画风按类型区分，同名不同版提醒，摘要只发送数量", () => {
  const rows = [1, 2].map(revision => ({ code: "E0" + revision, progress: {
    total: 1, ready: 1, locations: [], profileVersions: [
      { kind: "style", name: "内部名称", revision: 1 }, { kind: "voice", name: "内部名称", revision }
    ],
  } }));
  assert.deepEqual(profileConflicts(rows), ["声线 · 内部名称 · E01 用 v1，E02 用 v2"]);
  assert.match(seasonBrief(rows), /1 处版本差异/);
  assert.ok(!seasonBrief(rows).includes("内部名称"));
});
