import test from "node:test";
import assert from "node:assert/strict";
import { directorEvents } from "../src/features/canvas/directorEvents.ts";
import { mediaLink, webUrl } from "../src/shared/webUrl.ts";

test("one director feed per session, independent cursors and safe replay", () => {
  const original = globalThis.EventSource;
  const streams = [];
  globalThis.EventSource = class {
    constructor(url) { this.url = url; streams.push(this); }
    close() { this.closed = true; }
    send(id, data = '{"kind":"token"}') { this.onmessage({lastEventId:String(id),data}); }
  };
  try {
    const a = [], b = [];
    const first = directorEvents("s", 1, (_,event) => a.push(event.lastEventId));
    streams[0].send(2);
    streams[0].send(3, "{");
    const second = directorEvents("s", 1, (_,event) => b.push(event.lastEventId));
    assert.equal(streams.length, 2);
    assert.equal(streams[0].closed, true);
    streams[0].send(4);
    streams[1].send(2);
    streams[1].send(3);
    streams[1].send(3);
    first();
    assert.ok(!streams[1].closed);
    streams[1].send(4);
    second();
    assert.ok(streams[1].closed);
    assert.deepEqual(a, ["2", "3"]);
    assert.deepEqual(b, ["2", "3", "4"]);
  } finally { globalThis.EventSource = original; }
});

test("reject malformed external links and keep valid internal media", () => {
  assert.equal(webUrl("https://example.com/p")?.hostname, "example.com");
  assert.equal(mediaLink("/v1/workflow-media/a.png"), "/v1/workflow-media/a.png");
  for (const raw of [null,"not a URL","javascript:void(0)","file:///a","https://user:pass@example.com","//invalid","/v1/workflow-media/../other"]) {
    assert.equal(mediaLink(raw), undefined);
  }
});
