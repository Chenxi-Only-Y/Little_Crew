import assert from "node:assert/strict";
import test from "node:test";
import { editorPreference, resolveEditor } from "../src/shared/api/editorChoice.ts";

const both = { openfilm: true, jianying: true, none: true };
test("explicit project selection wins, including stopping at video", () => {
  assert.equal(resolveEditor("jianying", "openfilm", both, false).value, "jianying");
  assert.deepEqual(resolveEditor("none", "openfilm", both, false), { value: "none", ready: false });
  assert.deepEqual(resolveEditor("auto", "none", both, false), { value: "none", ready: false });
});
test("disabled pinned editor cannot silently hand off to a different editor", () => {
  const available = { ...both, jianying: false };
  assert.deepEqual(resolveEditor("auto", "jianying", available, false), { value: "jianying", ready: false });
  assert.deepEqual(resolveEditor("jianying", "openfilm", available, false), { value: "jianying", ready: false });
});
test("automatic selection waits for detection and supports old profiles", () => {
  assert.equal(editorPreference(null), "auto");
  assert.equal(editorPreference("invalid"), "auto");
  assert.equal(resolveEditor("auto", "auto", both, true).ready, false);
  assert.equal(resolveEditor("auto", "auto", both, false).value, "openfilm");
  assert.equal(resolveEditor("auto", "auto", { ...both, openfilm: false }, false).value, "jianying");
});
