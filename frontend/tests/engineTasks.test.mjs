import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { freeChoices, pickerChoices } from "../src/features/canvas/engineTasks.ts";

const catalog = JSON.parse(readFileSync(new URL("../../contracts/engines.json", import.meta.url), "utf8"));
const engines = Object.entries(catalog.engines).map(([id, entry]) => ({
  id, title: entry.title,
  products: Object.entries(entry.products).map(([id, p]) => ({ id, title: p.title })),
}));
const rows = menu => menu.groups.flatMap(group => group.items);
const ids = menu => rows(menu).map(p => p.id);

test("standalone creations and explicit free connections", () => {
  assert.deepEqual(freeChoices().map(type => type.title), ["文字", "图片", "视频"]);
  assert.deepEqual(freeChoices("script.draft").map(type => type.id), ["image", "video"]);
  assert.deepEqual(freeChoices("shot.image").map(type => type.id), ["image", "video"]);
  assert.deepEqual(freeChoices("review.verdict"), []);
});

test("common actions create specific nodes, all functions retain every product exactly once", () => {
  const common = pickerChoices(engines, "", false);
  assert.deepEqual(ids(common), ["script.draft", "shot.list", "character.anchor_set", "scene.image", "shot.video"]);
  assert.ok(common.more && !common.blank);
  const all = pickerChoices(engines, "", true);
  assert.ok(all.blank && rows(all).every(item => item.label && item.detail));
  assert.deepEqual(ids(all).sort(), engines.flatMap(e => e.products.map(p => p.id)).sort());
});

test("search supports plain language, existing titles and product IDs", () => {
  for (const [query, expected] of Object.entries({ "穿帮": "continuity.report", "配音": "shot.voice",
    "镜头表": "shot.list", "分镜表": "shot.list", "SHOT.VIDEO": "shot.video", "初稿": "script.draft" })) {
    assert.equal(ids(pickerChoices(engines, query, false))[0], expected);
  }
  assert.equal(ids(pickerChoices(engines, "审核", true)).length, 4);
});

test("check adjacent shots directly from frames or videos", () => {
  for (const type of ["shot.image", "shot.video"]) {
    assert.ok(ids(pickerChoices(engines, "", false, type)).includes("continuity.report"));
  }
});

test("only available downstream actions appear and plugin restrictions stay in force", () => {
  const allowed = engines.filter(e => ["video", "voice"].includes(e.id));
  const linked = pickerChoices(allowed, "", false, "shot.image");
  assert.deepEqual(ids(linked), ["shot.video", "shot.voice"]);
  assert.ok(!linked.more && !linked.blank);
  assert.equal(pickerChoices(allowed, "", true, "shot.image").blank, false);
  assert.deepEqual(ids(pickerChoices(allowed, "白模", false)), []);
  assert.deepEqual(ids(pickerChoices([], "", false, "episode.master")), []);
});

test("duplicates are excluded from shortcuts but retain their explanation in search", () => {
  const options = engines.map(e => ({...e, products: e.products.map(p =>
    p.id === "shot.list" ? { ...p, unavailable: "本集已存在" } : p)}));
  assert.ok(!ids(pickerChoices(options, "", false)).includes("shot.list"));
  assert.equal(rows(pickerChoices(options, "分镜表", false))[0].unavailable, "本集已存在");
});
