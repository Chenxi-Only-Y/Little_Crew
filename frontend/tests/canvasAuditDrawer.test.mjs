import assert from "node:assert/strict";
import test from "node:test";
import { createRequire } from "node:module";
import { build } from "esbuild";
import { fileURLToPath } from "node:url";

const require = createRequire(import.meta.url);
const bundled = await build({
  entryPoints: [fileURLToPath(new URL("../src/features/canvas/DirectorDrawer.tsx", import.meta.url))],
  bundle: true, write: false, format: "cjs", platform: "node", packages: "external", jsx: "automatic",
  loader: { ".png": "dataurl", ".svg": "dataurl", ".css": "empty" },
});

function proposal(extra = {}) {
  const affected = [
    { id: "final", title: "终稿", requires: [] },
    { id: "list", title: "镜头表", requires: ["final"] },
    { id: "master", title: "成片", requires: ["list"] },
    { id: "scene", title: "场景", requires: ["final"] },
  ];
  return {
    kind: "proposal", id: "p", op: "plan", cost: {}, expectedPlanVersion: "v1",
    affected, previewNodes: affected.filter(n => n.id !== "final"), ...extra,
  };
}

// Render the actual drawer's button handlers. No browser profile, providers or media endpoints.
async function drawer(t, card, { state, storage = new Map(), recent = [], canvasProjects = [], onChooseCanvas } = {}) {
  const calls = [], previews = [];
  const slots = [];
  let cursor, effects, tree;
  const hooks = {
    ...require("react"),
    useState(initial) {
      const i = cursor++;
      if (!(i in slots)) slots[i] = typeof initial === "function" ? initial() : initial;
      return [slots[i], next => { slots[i] = typeof next === "function" ? next(slots[i]) : next; }];
    },
    useEffect(callback, deps) {
      const i = cursor++, prior = slots[i];
      slots[i] = deps;
      if (!prior || !deps || deps.length !== prior.length || deps.some((v, j) => v !== prior[j])) effects.push(callback);
    },
    useMemo: callback => callback(),
    useRef: current => slots[cursor++] ??= { current },
    useId: () => "drawer-" + cursor++,
  };
  const mod = { exports: {} };
  const mock = id => id === "@aora-bot/react" ? { CHARACTER_STATES: [] } : id === "react" ? hooks :
    id === "react-dom" ? { ...require(id), createPortal: children => children } : require(id);
  new Function("module", "exports", "require", bundled.outputFiles[0].text)(mod, mod.exports, mock);
  const session = {
    id: "s", planVersion: "v1", projectId: "board", episodeId: "E01",
    recent, running: [], unresolved: [], tasks: [], pending: state ? [] : [card],
    proposals: state ? [{ card, state }] : [],
  };
  for (const [name, value] of Object.entries({
    localStorage: { getItem: key => storage.get(key) ?? null, setItem: (key, val) => storage.set(key, val) },
    fetch: async (url, init) => {
      calls.push([url, init?.body ? JSON.parse(init.body) : undefined]);
      if (url === "/v1/director/session" || url === "/v1/director/s/state") return Response.json(session);
      if (url === "/v1/director/s/confirm") return Response.json({ planVersion: "v1" });
      throw new Error("unexpected endpoint " + url);
    },
  })) {
    const prior = Object.getOwnPropertyDescriptor(globalThis, name);
    Object.defineProperty(globalThis, name, { value, configurable: true });
    t.after(() => prior ? Object.defineProperty(globalThis, name, prior) : delete globalThis[name]);
  }
  const props = {
    host: {}, open: true, view: "side", title: "测试", code: "E01", conversationId: "board", canvasProjects, onChooseCanvas,
    nodes: [{ id: "final", title: "终稿", artifact: "script.final" }], results: {},
    context: () => ({ request: { episodeId: "E01" }, edits: {} }),
    onApply() {}, onPreviewNodes: nodes => previews.push(nodes.map(n => n.id)),
  };
  function render() {
    cursor = 0;
    effects = [];
    tree = mod.exports.DirectorDrawer(props);
    for (const callback of effects) {
      // Run only session bootstrap, thread persistence and canvas preview, never auto-dispatch or polling.
      if (/openSession\(|onPreviewNodes|setItem\(storageKey/.test(String(callback))) callback();
    }
  }
  function findElements(type, element = tree) {
    if (!element || typeof element !== "object") return [];
    if (Array.isArray(element)) return element.filter(Boolean).flatMap(el => findElements(type, el));
    if (element.type === type) return [element.props];
    return element.props?.children ? findElements(type, element.props.children) : [];
  }
  const buttons = () => findElements("button");
  const status = () => findElements("p").find(p => p.role === "status")?.children;
  const pills = () => buttons().filter(b => b.className?.split(" ").includes("director-node-pill"));
  const confirm = () => buttons().find(b => b.className === "director-confirm");
  const selected = () => pills().filter(p => p["aria-pressed"]).map(p => p.children[0].props.children);
  const click = title => {
    const b = pills().find(p => p.children[0].props.children === title);
    assert.ok(b && !b.disabled, title);
    b.onClick();
    render();
  };
  render();
  await new Promise(resolve => setImmediate(resolve));
  render();
  return { buttons, pills, confirm, selected, click, render, calls, storage, previews, status };
}

test("a season message jumps to its source without copying it into another episode's private history", async t => {
  const jumps = [];
  const recent = [{ seq: 10, kind: "answer", reply: "灯塔亮了", originBoard: "source", originEpisode: "E02" }];
  const canvasProjects = [{ id: "work", title: "测试", episodes: [
    { id: "board", code: "E01", title: "出发" }, { id: "source", code: "E02", title: "归来" },
  ] }];
  const d = await drawer(t, proposal(), { recent, canvasProjects, onChooseCanvas: (...args) => jumps.push(args) });
  const link = d.buttons().find(button => button.className === "director-origin");
  assert.ok(link && link.children.includes("E02"));
  link.onClick();
  assert.deepEqual(jumps, [["work", "source"]]);
  assert.doesNotMatch(d.storage.get("lc-director-thread:board"), /灯塔亮了/);
  assert.ok(!d.calls.some(([path]) => path.endsWith("/confirm")));
});

test("older messages can reattach a local image without resending or exposing arbitrary links", async t => {
  const photo = { kind: "image", name: "upload.png", url: "/v1/workflow-media/" + "a".repeat(32) + ".png" };
  const recent = [{ kind: "user", message: "这个作为本系列女主", seq: 12, messageId: "old",
    attachments: [photo, { ...photo, url: "https://example.invalid/not-an-upload.png" }] }];
  const storage = new Map([["lc-director-thread:board", JSON.stringify({
    sessionId: "s", messages: [{ type: "user", text: recent[0].message, id: "user:old", attachmentNames: [photo.name] }],
  })]]);
  const d = await drawer(t, proposal(), { storage, recent });
  const reuse = () => d.buttons().filter(b => b.className === "director-reuse-image");
  assert.equal(reuse().length, 1);
  reuse()[0].onClick();
  d.render();
  assert.ok(reuse()[0].disabled);
  assert.deepEqual(JSON.parse(storage.get("lc-director-thread:board")).attachments, [photo]);
  assert.ok(!d.calls.some(([path]) => path.endsWith("/message")));
});

test("removing a required input deselects only dependent nodes, then reselect restores prerequisites", async t => {
  const d = await drawer(t, proposal());
  assert.deepEqual(d.selected(), ["终稿", "镜头表", "成片", "场景"]);
  d.click("镜头表");
  assert.deepEqual(d.selected(), ["终稿", "场景"]);
  d.click("终稿");
  assert.deepEqual(d.selected(), []);
  assert.ok(d.confirm().disabled);
  d.click("成片");
  assert.deepEqual(d.selected(), ["终稿", "镜头表", "成片"]);
  d.confirm().onClick();
  await new Promise(resolve => setImmediate(resolve));
  const request = d.calls.find(([, body]) => body?.decision === "approve");
  assert.deepEqual(request?.[1].selectedNodeIds, ["final", "list", "master"]);
});

test("canvas ghost nodes follow the selected subset and never duplicate an existing input", async t => {
  const d = await drawer(t, proposal());
  assert.deepEqual(d.previews.at(-1), ["list", "master", "scene"]);
  d.click("镜头表");
  assert.deepEqual(d.previews.at(-1), ["scene"]);
  d.click("场景");
  assert.deepEqual(d.previews.at(-1), []);
});

test("editing selection after first high-risk click disarms the confirmation", async t => {
  const d = await drawer(t, proposal({ highRisk: true }));
  d.confirm().onClick();
  d.render();
  d.click("场景");
  d.confirm().onClick();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(d.calls.filter(([, body]) => body?.decision === "approve").length, 0);
});

test("reopening a pending card restores its partial choice, including an empty selection", async t => {
  const d = await drawer(t, proposal());
  d.click("镜头表");
  const restored = await drawer(t, proposal(), { storage: d.storage });
  assert.deepEqual(restored.selected(), ["终稿", "场景"]);
  restored.click("终稿");
  const empty = await drawer(t, proposal(), { storage: d.storage });
  assert.deepEqual(empty.selected(), []);
  assert.ok(empty.confirm().disabled);
});

for (const state of ["applied", "rejected", "failed", "stale"]) {
  test(state + " proposals have no actionable selection controls", async t => {
    const d = await drawer(t, proposal({ stale: state === "stale" }), { state: state === "stale" ? undefined : state });
    assert.ok(!d.confirm() || d.confirm().disabled);
    assert.ok(d.pills().every(b => b.disabled));
  });
}

test("server receipts show distinct states after reopening a conversation", async t => {
  const labels = [];
  for (const state of ["applied", "failed", "rejected", "applying"]) {
    const d = await drawer(t, proposal(), { state });
    labels.push(d.status());
  }
  assert.ok(labels.every(Boolean));
  assert.equal(new Set(labels).size, 4, JSON.stringify(labels));
});

test("a server-confirmed result supersedes a cached unverified receipt", async t => {
  const card = proposal();
  const messages = [{ type: "proposal", id: card.id, value: card, state: "unverified", note: "回执待核对" }];
  const storage = new Map([["lc-director-thread:board", JSON.stringify({ messages, sessionId: "s" })]]);
  const d = await drawer(t, card, { state: "applied", storage });
  assert.match(d.status(), /应用|成功|完成/);
});

test("recovered selection ignores unknown IDs and closes required dependencies", async t => {
  const storage = new Map([["lc-director-thread:board", JSON.stringify({
    sessionId: "s", nodeSelection: { p: ["master", "deleted"] }, messages: [{ type: "proposal", id: "p", value: proposal() }],
  })]]);
  const d = await drawer(t, proposal(), { storage });
  assert.deepEqual(d.selected(), ["终稿", "镜头表", "成片"]);
  assert.deepEqual(d.previews.at(-1), ["list", "master"]);
});

for (const op of ["edit", "add", "remove", "link", "batch", "production"]) {
  test(op + " atomic confirmations don't send incidental node IDs", async t => {
    const d = await drawer(t, proposal({ op, supportsSelection: false }));
    assert.deepEqual(d.previews.at(-1), ["list", "master", "scene"]);
    assert.equal(d.pills().length, 0);
    d.confirm().onClick();
    await new Promise(resolve => setImmediate(resolve));
    const approval = d.calls.find(([, body]) => body?.decision === "approve");
    assert.ok(approval && !("selectedNodeIds" in approval[1]));
  });
}

test("selectable free batches still submit only selected nodes with prerequisites", async t => {
  const d = await drawer(t, proposal({ op: "batch", supportsSelection: true }));
  d.click("镜头表");
  d.confirm().onClick();
  await new Promise(resolve => setImmediate(resolve));
  const approval = d.calls.find(([, body]) => body?.decision === "approve");
  assert.deepEqual(approval?.[1].selectedNodeIds, ["final", "scene"]);
});
