import assert from "node:assert/strict";
import test from "node:test";
import { placeVoice } from "../src/features/canvas/voicePlacement.ts";

const cue = { speaker: "洛野", line: "车到了", startSec: 3.8, endSec: 7 };
const reply = { speaker: "苏白粥", line: "嗯……", startSec: 0, endSec: .7 };
const clips = [{ seconds: 4 }, { seconds: 7, soundPlan: { lines: [cue] } },
  { seconds: 5, soundPlan: { lines: [reply] } }];
const rows = [{ ...cue, start: 0, end: 2 }, { ...reply, start: 2.2, end: 2.7 }];

test("preserve line source offsets while mapping paired shots to the film clock", () => {
  assert.deepEqual(placeVoice(clips, rows), [{ start: 0, end: 2, at: 7.8 }, { start: 2.2, end: 2.7, at: 11 }]);
});
test("do not auto-dub the wrong speaker or clip a long line", () => {
  assert.throws(() => placeVoice(clips, [...rows].reverse()), /顺序/);
  assert.throws(() => placeVoice(clips, [rows[0], { ...rows[1], end: 3 }]), /时长/);
  assert.deepEqual(placeVoice(clips, []), []);
});
