import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { transformSync } from "esbuild";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import * as collection from "../src/features/canvas/assetCollection.ts";
import * as placement from "../src/features/canvas/voicePlacement.ts";

const require = createRequire(import.meta.url);
const pass = ({ children }) => children;
const Button = ({ children, disabled, className }) => React.createElement("button", { disabled, className }, children);
const noop = () => {};
const forbidden = () => assert.fail("Rendering a panel must not submit work");
const query = (value = {}) => ({
  useQueryClient: () => ({}),
  useQuery: () => value,
  useMutation: () => ({ mutate: forbidden }),
});

// Render only the panel under test. Never load a real editor, open a socket or request media.
function component(file, mocks = {}, expose = "") {
  const text = readFileSync(new URL("../src/features/" + file + ".tsx", import.meta.url), "utf8");
  const { code } = transformSync(text + expose, { loader: "tsx", jsx: "automatic", format: "cjs" });
  const module = { exports: {} };
  const deps = {
    react: React,
    "@tanstack/react-query": query(),
    "../../shared/ui/primitives": { Button, Modal: pass },
    "../../app/NavigationAction": { NavigationAction: pass },
    "../../shared/api/client": { seriesAssetsKey: () => ["assets"] },
    "./ExternalEditors": { Dock: pass, message: String },
    "./voicePlacement": placement,
    ...mocks,
  };
  const inject = id => deps[id] ?? (["react/jsx-runtime", "lucide-react"].includes(id) ? require(id) : {});
  new Function("module", "require", "localStorage", "document", "window", code)(
    module, inject, mocks.storage ?? { getItem: () => null }, mocks.document, mocks.window);
  return module.exports;
}
const render = (Panel, props) => renderToStaticMarkup(React.createElement(Panel, props));

// Exercise the panel's initial asynchronous resource load with a synthetic store or
// metadata provider. No DOM player, bridge, network, or timer ever starts.
function mountPanel(file, mocks, props) {
  const state = [], effects = [];
  let cursor = 0;
  const hooks = {
    ...React,
    useState(seed) {
      const i = cursor++;
      if (!(i in state)) state[i] = typeof seed === "function" ? seed() : seed;
      return [state[i], value => { state[i] = typeof value === "function" ? value(state[i]) : value; }];
    },
    useEffect(callback) { effects.push(callback); },
  };
  const loaded = component(file, { ...mocks, react: hooks });
  const snapshot = () => {
    cursor = 0;
    effects.length = 0;
    return render(loaded.default ?? loaded.TimelineEditor, props);
  };
  const initial = snapshot();
  const cleanup = effects[0]();
  return { initial, async settled() {
    await new Promise(resolve => setImmediate(resolve));
    const html = snapshot();
    cleanup?.();
    return html;
  } };
}

test("an empty canvas previs node cannot inherit an unrelated standalone layout", () => {
  const standalone = { layouts: [{ shotId: "standalone-shot" }], edits: {}, previews: {} };
  const { PrevisPage } = component("inspector/PrevisPage", {
    storage: { getItem: () => JSON.stringify(standalone) },
    "./PrevisEditor": { PrevisEditor: ({ session }) => session?.layouts[0]?.shotId || "empty" },
  });
  const input = { workspaceId: "a", basis: "[]", layouts: [], running: false };
  assert.match(render(PrevisPage, input), /standalone-shot/);
  assert.doesNotMatch(render(PrevisPage, { ...input, node: "白模预演", nodeId: "layout:A" }), /standalone-shot/);
});

function renderTask(boardId) {
  const task = { boardId, seriesKey: "series", episodeId: "E01", runId: "abc123abc123", kind: "engine-workflow",
    state: "failed", models: [], failures: [], jobs: [], recovery: { scope: {} }, createdAt: 10, finishedAt: 11 };
  const { Tasks } = component("runs/TaskCenter", {
    "@radix-ui/react-dialog": { Title: pass, Close: pass },
    "@tanstack/react-query": query({ data: { tasks: [task], running: 0 } }),
    "./useRuns": { runLabels: { failed: "失败" } },
    "../../app/workspace/projects": { readProjects: () => [{ id: "series", episodes: [{ id: "new", code: "E01" }] }] },
  }, "\nexport { Tasks };");
  return render(Tasks, { navigate: forbidden, close: noop, focus: "" });
}

test("task navigation makes a distinction between legacy IDs and a deleted board", () => {
  assert.match(renderTask("new"), /打开画布/);
  assert.match(renderTask(undefined), /重试计划/);
  assert.doesNotMatch(renderTask("deleted"), /打开画布|重试计划/);
});

const exportButton = html => html.match(/<button[^>]*class="app-nav-primary"[^>]*>/)?.[0];
function mixedTimeline() {
  const players = [];
  const panel = mountPanel("canvas/TimelineEditor", {
    "./PolishPanel": { PolishPanel: () => null },
    document: { createElement(kind) {
      const stub = { kind, duration: kind === "video" ? 2.75 : 4, removeAttribute: noop, load: noop };
      players.push(stub);
      return stub;
    } },
    window: { setTimeout: noop, clearTimeout: noop },
  }, {
    sources: [
      { kind: "video", source: "/v1/workflow-media/" + "a".repeat(32) + ".mp4", label: "known", seconds: 5 },
      { kind: "video", source: "/v1/workflow-media/" + "b".repeat(32) + ".mp4", label: "upload", seconds: 6, uploaded: true },
      { kind: "audio", source: "/v1/workflow-media/" + "c".repeat(32) + ".wav", label: "music" },
    ],
    busy: false, onExport: forbidden, onChange: forbidden,
  });
  return { panel, players };
}

test("mixed timeline waits for metadata and ignores a stale 6-second upload placeholder", async () => {
  const { panel, players } = mixedTimeline();
  assert.match(exportButton(panel.initial), /disabled/);
  assert.deepEqual(players.map(player => player.kind), ["video", "audio"]);
  for (const player of players.reverse()) player.onloadedmetadata();
  const ready = await panel.settled();
  assert.doesNotMatch(exportButton(ready), /disabled/);
  assert.match(ready, /00:07\.75/);
});

test("a failed metadata lookup cannot silently deliver a partial edit", async () => {
  const { panel, players } = mixedTimeline();
  players[0].onerror();
  players[1].onloadedmetadata();
  const failed = await panel.settled();
  assert.match(failed, /无法读取素材时长/);
  assert.match(exportButton(failed), /disabled/);
});

test("Jianying attention without a task ID offers an exit, never a phantom query or resubmission", async () => {
  for (const taskId of [undefined, "task-123"]) {
    const calls = [];
    const panel = mountPanel("canvas/JianyingDock", {
      storage: { getItem: () => "ticket" },
      "../../shared/api/externalEditors": { async jianyingCommand(body) {
        calls.push(body.action);
        return { ticket: "ticket", taskId, status: "attention", seconds: 5, count: 1, notes: [], message: "待授权" };
      } },
    }, { scope: "a", sources: [], blocked: false, onImport: forbidden });
    const html = await panel.settled();
    assert.deepEqual(calls, ["read"]);
    assert.doesNotMatch(html, /确认使用积分/);
    if (taskId) assert.match(html, /查询原任务/);
    else {
      assert.doesNotMatch(html, /查询原任务/);
      assert.match(html, /未收到任务号.*返回剪辑设置/);
    }
  }
});

test("Jianying storage access failure displays a warning without sending a request", async () => {
  const panel = mountPanel("canvas/JianyingDock", {
    storage: { getItem() { throw Error("Storage blocked"); } },
    "../../shared/api/externalEditors": { jianyingCommand: forbidden },
  }, { scope: "a", sources: [], blocked: false, onImport: forbidden });
  assert.match(await panel.settled(), /无法读取上次任务/);
});

test("the asset picker distinguishes a failed lookup from an empty video category", () => {
  const renderAssets = result => {
    const { SeriesAssetLibrary } = component("canvas/SeriesAssetLibrary", {
      "@tanstack/react-query": query(result), "./assetCollection": collection,
    });
    return render(SeriesAssetLibrary, { series: { key: "a", title: "测试", episodes: [] },
      episode: "E01", onClose: noop, pick: { kinds: ["video"], onUse: forbidden } });
  };
  const empty = renderAssets({ data: { assets: [], characters: [] } });
  assert.match(empty, /本作品暂无视频/);
  assert.match(empty, /全作品.*本季.*本集/);
  assert.match(renderAssets({ error: Error("读取失败") }), /读取失败.*重试/);
});

test("editor docks start with no implicit export, project submission or media request", () => {
  const props = { scope: "a", sources: [], onClose: noop, onInternal: noop, onImport: forbidden };
  const { default: Jy } = component("canvas/JianyingDock", {
    "../../shared/api/externalEditors": { jianyingCommand: forbidden },
  });
  const { default: Film } = component("canvas/OpenFilmDock", {
    "./FilmGateway": { FilmGateway: () => null },
    "../../shared/api/externalEditors": { filmCommand: forbidden },
  });
  const jy = render(Jy, { ...props, blocked: true });
  assert.match(jy, /disabled=""[^>]*>本地分析剪点/);
  assert.doesNotMatch(jy, /使用积分/);
  assert.match(render(Film, props), /正在准备后台剪辑/);
  assert.match(render(Film, { ...props, cliOnly: true }), /正在打开 OpenFilm/);
});

test("OpenFilm unavailable on reopening a saved project shows a retry, never a new project", async () => {
  const calls = [];
  const panel = mountPanel("canvas/OpenFilmDock", {
    "./FilmGateway": { FilmGateway: () => null },
    "../../shared/api/externalEditors": { async filmCommand(request) {
      calls.push(request);
      throw Error("OpenFilm 未连接");
    } },
  }, { origin: { project: "prior", revision: "r1" }, scope: "board-1", sources: [], onImport: forbidden });
  const failed = await panel.settled();
  assert.deepEqual(calls, [{ action: "reopen", scope: "board-1", project: "prior", background: true }]);
  assert.match(failed, /OpenFilm 未连接.*内置剪辑台.*重新连接/);
});
