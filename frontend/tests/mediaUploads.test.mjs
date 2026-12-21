import test from "node:test";
import assert from "node:assert/strict";
import { mediaSizeError, uploadWorkflowFrame, uploadWorkflowVideo, uploadTimelineMedia, uploadWorkflowAudio } from "../src/shared/api/client.ts";

test("file limits distinguish empty uploads from large originals", () => {
  for (const [type, mb] of [["image", 32], ["audio", 96], ["video", 256]]) {
    assert.match(mediaSizeError({ size: 0 }, type), /为空/);
    assert.equal(mediaSizeError({ size: mb * 1024 ** 2 }, type), "");
    assert.match(mediaSizeError({ size: mb * 1024 ** 2 + 1 }, type), new RegExp(mb + " MB"));
  }
});

test("original files are posted without converting to data URLs, preserving clip options", async t => {
  const calls = [];
  t.mock.method(globalThis, "fetch", async (path, init) => {
    calls.push([path, init]);
    return Response.json({ frame: "sample", audio: "audio", video: "video", seconds: 8 });
  });
  const file = new Blob([new Uint8Array(7 * 1024 ** 2)]);
  const motionReference = { mode: "action", startMs: 8000, endMs: 12000 };
  await uploadWorkflowFrame(file);
  await uploadWorkflowVideo(file, motionReference);
  await uploadTimelineMedia(file, "video");
  await uploadTimelineMedia(file, "audio");
  await uploadWorkflowAudio(file);
  assert.deepEqual(calls.map(([url]) => url), ["frames", "videos", "videos", "audio", "audio"].map(x => "/v1/workflow-" + x));
  for (const [, init] of calls) {
    assert.equal(init.method, "POST");
    assert.equal(init.body, file);
    assert.equal(init.headers["Content-Type"], "application/octet-stream");
  }
  assert.deepEqual(calls.map(([, init]) => JSON.parse(init.headers["X-Little-Crew-Upload"] ?? "{}")),
    [{}, { motionReference }, { timeline: true }, { timeline: true }, {}]);
  await assert.rejects(uploadWorkflowFrame({ size: 33 * 1024 ** 2 }), /32 MB/);
  assert.equal(calls.length, 5);
});
