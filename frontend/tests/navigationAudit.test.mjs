import assert from "node:assert/strict";
import test from "node:test";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import { build } from "esbuild";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";

const require = createRequire(import.meta.url);
const { QueryClient, QueryClientProvider } = require("@tanstack/react-query");

async function component(name, imports = {}) {
  const bundle = await build({
    entryPoints: [fileURLToPath(new URL("../src/app/" + name, import.meta.url))],
    bundle: true, write: false, format: "cjs", platform: "node", packages: "external", jsx: "automatic",
    loader: { ".png": "dataurl", ".svg": "dataurl", ".css": "empty" },
  });
  const mod = { exports: {} };
  new Function("module", "exports", "require", bundle.outputFiles[0].text)(mod, mod.exports, key => imports[key] ?? require(key));
  return mod.exports;
}
function globals(t, values) {
  for (const [key, value] of Object.entries(values)) {
    const previous = Object.getOwnPropertyDescriptor(globalThis, key);
    Object.defineProperty(globalThis, key, { configurable: true, value });
    t.after(() => previous ? Object.defineProperty(globalThis, key, previous) : delete globalThis[key]);
  }
}

const navigation = await component("AppNavigation.tsx");
const { useHomeScroll } = await component("home/useHomeScroll.ts");
const projects = ["alpha", "beta"].map(id => ({
  id, title: id, episodes: [1, 2].map(n => ({id: id + n, code: "E0" + n, title: "episode " + n})),
}));

function navigationFixture(t, href, storage = {}) {
  const url = new URL(href, "http://localhost");
  const items = { "lc-workspace-projects:2": JSON.stringify(projects), ...storage };
  globals(t, {
    window: new EventTarget(), location: url, sessionStorage: {getItem: () => null},
    localStorage: { getItem: key => items[key] ?? null },
  });
  t.mock.method(React, "useSyncExternalStore", (_subscribe, snapshot) => snapshot());
  const client = new QueryClient();
  t.after(() => client.clear());
  for (const key of ["blender-plugin", "jianying-installation", "openfilm-installation"])
    client.setQueryData([key], { enabled: true });
  return () => renderToStaticMarkup(React.createElement(QueryClientProvider, { client },
    React.createElement(navigation.AppNavigation, { actionHostRef: () => {} })));
}

test("on desktop restart, home chat restores the last project's actual episode", t => {
  navigationFixture(t, "/", { "lc-active-episode": "project=beta&episode=beta2" });
  const route = new URL(navigation.workspaceDirectorHref("/"), location.origin);
  assert.equal(route.searchParams.get("project"), "beta");
  assert.equal(route.searchParams.get("episode"), "beta2");
});
test("an invalid project URL cannot silently select an unrelated asset library", t => {
  const html = navigationFixture(t, "/workspace?project=gone&episode=gone1")();
  assert.match(html, /<button[^>]*disabled[^>]*>资产库<\/button>/);
});
test("director links keep the selected canvas and discard stale shot and node when switching studios", t => {
  navigationFixture(t, "/");
  const surface = "/workspace/previs?project=beta&episode=beta2&node=x&shot=42";
  const route = new URL(navigation.workspaceDirectorHref(surface, undefined, "compact"), location.origin);
  assert.equal(navigation.directorSurfaceHref(route), surface);
  const next = new URL(navigation.withOpenDirector(navigation.workspaceEditingHref(surface), route.href), location.origin);
  assert.equal(navigation.directorSurfaceHref(next), "/workspace/editing?project=beta&episode=beta2");
  assert.equal(navigation.directorView(next), "compact");
  const external = new URL("/workspace/director?surface=https://example.invalid/", location.origin);
  assert.equal(navigation.directorSurfaceHref(external), "/workspace");
});

function scrollFixture(t, fromPage, reduced = false) {
  let cleanup;
  t.after(() => cleanup?.());
  const win = new EventTarget();
  const screens = ["home-top", "workflow", "crew"].map(id => ({
    id, querySelector: () => null, style: {setProperty() {}}, getBoundingClientRect: () => ({height: 800}),
  }));
  class FakeNode extends EventTarget {}
  const overlay = new FakeNode();
  const root = Object.assign(new FakeNode(), {
    querySelectorAll: () => screens, getBoundingClientRect: () => ({ top: -win.scrollY }),
    contains: el => el === root,
  });
  let frame;
  Object.assign(win, {
    scrollY: 800 * fromPage, innerHeight: 800, matchMedia: () => ({matches: reduced}),
    requestAnimationFrame: fn => { frame = fn; return 1; }, cancelAnimationFrame: () => { frame = undefined; },
    scrollTo: ({top}) => { win.scrollY = top; },
  });
  globals(t, {
    window: win, document: { documentElement: { scrollHeight: 2400 } }, Node: FakeNode, Element: FakeNode,
    ResizeObserver: class { observe() {} disconnect() {} }, performance: { now: () => 0 },
  });
  t.mock.method(React, "useState", value => [value, () => {}]);
  t.mock.method(React, "useEffect", effect => { cleanup = effect(); });
  useHomeScroll({current: root});
  return {
    wheel: (deltaY, ctrlKey = false, outside = false, handled = false) => {
      const event = Object.assign(new Event("wheel", { cancelable: true }), { deltaX: 0, deltaY, ctrlKey });
      if (handled) event.preventDefault();
      const origin = outside ? overlay : root;
      Object.defineProperty(event, "target", {value: origin});
      origin.dispatchEvent(event);
      win.dispatchEvent(event);
      return event.defaultPrevented;
    },
    swipe: outside => {
      const origin = outside ? overlay : root;
      for (const [type, y] of [["touchstart", 500], ["touchmove", 200], ["touchend", 120]]) {
        const point = {clientX: 60, clientY: y};
        const event = Object.assign(new Event(type, {cancelable: true}), {
          touches: type === "touchend" ? [] : [point], changedTouches: [point],
        });
        Object.defineProperty(event, "target", {value: origin});
        origin.dispatchEvent(event);
        win.dispatchEvent(event);
      }
    },
    at: ms => { frame?.(ms); return win.scrollY; },
  };
}
test("hero transition is still running at 660 ms and finishes at 1120 ms", t => {
  const view = scrollFixture(t, 0);
  assert.ok(view.wheel(1));
  assert.ok(view.at(660) < 800);
  assert.equal(view.at(1120), 800);
});
test("standard page transition completes at 660 ms, ignoring browser zoom gestures", t => {
  const view = scrollFixture(t, 1);
  assert.equal(view.wheel(1, true), false);
  assert.ok(view.wheel(1));
  assert.equal(view.at(660), 1600);
});
test("reduced-motion hero completes at 220 ms", t => {
  const view = scrollFixture(t, 0, true);
  assert.ok(view.wheel(1));
  assert.equal(view.at(220), 800);
});
test("a wheel gesture on the director drawer or task center cannot flip the home page", t => {
  const view = scrollFixture(t, 0);
  assert.equal(view.wheel(1, false, true), false);
  assert.equal(view.at(1120), 0);
});
test("handled scroll gestures and swipes inside overlays are not consumed by the home page", t => {
  const view = scrollFixture(t, 0);
  view.wheel(1, false, false, true);
  assert.equal(view.at(1120), 0);
  view.swipe(true);
  assert.equal(view.at(1120), 0);
  view.swipe(false);
  assert.equal(view.at(1120), 800);
});

const { ModelApiSettings } = await component("settings/ModelApiSettings.tsx", {
  "@tanstack/react-query": { useQueryClient: () => ({invalidateQueries() {}}) },
});
const { DesktopWindowControls, DesktopDragStrip } = await component("DesktopWindowControls.tsx");
const archive = await component("workspace/workspaceArchive.ts");
const { Settings } = await component("settings/Settings.tsx", {
  "@tanstack/react-query": { useQueryClient: () => ({invalidateQueries() {}}) },
});
const pluginState = new Map();
const { PluginManager } = await component("settings/PluginManager.tsx", {
  "@tanstack/react-query": {
    useQuery: ({queryKey:[key]}) => ({
      data: pluginState.get(key) ?? { enabled:false, available:true, localPackage:true,
        node:true, installed:key === "jianying-installation" },
      refetch() {},
    }),
    useQueryClient: () => ({
      cancelQueries() {}, invalidateQueries() {}, setQueryData: ([key], state) => pluginState.set(key, state),
    }),
  },
});

// Execute component handlers against isolated hook state and synthetic responses.
function fixture(t, render) {
  let cursor;
  const slots = new Map();
  const effects = new Map();
  t.mock.method(React, "useEffect", (run, deps) => {
    const key = cursor++;
    const prior = effects.get(key);
    if (prior && deps && prior.deps && deps.every((item, i) => Object.is(item, prior.deps[i]))) return;
    prior?.dispose?.();
    effects.set(key, {deps, dispose: run()});
  });
  t.mock.method(React, "useState", initial => {
    const key = cursor++;
    if (!slots.has(key)) slots.set(key, typeof initial === "function" ? initial() : initial);
    return [slots.get(key), value => slots.set(key, typeof value === "function" ? value(slots.get(key)) : value)];
  });
  t.mock.method(React, "useRef", initial => {
    const key = cursor++;
    if (!slots.has(key)) slots.set(key, {current: initial});
    return slots.get(key);
  });
  t.after(() => effects.forEach(({dispose}) => dispose?.()));
  return () => {
    cursor = 0;
    return render();
  };
}
function findProps(node, match) {
  if (Array.isArray(node)) {
    for (const child of node) {
      const found = findProps(child, match);
      if (found) return found;
    }
  }
  if (!node?.props) return;
  return match(node.props) ? node.props : findProps(node.props.children, match);
}
const nextTurn = () => new Promise(resolve => setImmediate(resolve));

test("settings retain a failed request's retry control across tabs and recover after retry", async t => {
  let attempts = 0;
  globals(t, {fetch: async () => ++attempts === 1
    ? Response.json({error:"读取失败"}, {status:503})
    : Response.json({connections:[], credentials:[], imageServicesRevision:"fake"})});
  const render = fixture(t, () => Settings({}));
  const button = label => findProps(render(), p => p.onClick && React.Children.toArray(p.children).includes(label));
  render();
  await nextTurn();
  assert.ok(button("重试"));
  button("模型 API").onClick();
  button("外置服务").onClick();
  assert.ok(button("重试"));
  button("重试").onClick();
  render();
  await nextTurn();
  assert.equal(attempts, 2);
  assert.ok(button("添加连接"));
});

test("external service probes send the expected key and render a recoverable timeout", async t => {
  const calls = [];
  const fake = {id:"local-test", kind:"image", canStart:true, title:"Offline", address:""};
  globals(t, {fetch: async (url, options) => {
    if (url === "/v1/settings") return Response.json({connections:[fake], credentials:[]});
    calls.push([url, JSON.parse(options.body), options.headers["X-Little-Crew-Settings"]]);
    throw new Error("连接测试超时");
  }});
  const render = fixture(t, () => Settings({}));
  render();
  await nextTurn();
  const testButton = () => findProps(render(), p => p["aria-label"] === "测试 Offline");
  testButton().onClick();
  assert.ok(testButton().disabled);
  await nextTurn();
  assert.equal(testButton().disabled, false);
  assert.deepEqual(calls, [["/v1/settings/test", {key:fake.id}, "1"]]);
  assert.ok(findProps(render(), p => p.notice?.error && p.notice?.message === "连接测试超时"));
});

test("each activation calls only its intended plugin and never implicitly submits a production job", async t => {
  const calls = [];
  const endpoints = [
    ["剪映", "/v1/jianying", "Jianying", "enable"],
    ["Blender", "/v1/previs/plugin", "Previs", "enable"],
    ["OpenFilm", "/v1/openfilm", "OpenFilm", "plugin_enable"],
    ["ComfyUI", "/v1/settings/comfy-plugin", "Settings", "enable"],
  ];
  pluginState.clear();
  t.after(() => pluginState.clear());
  t.mock.method(React, "useSyncExternalStore", (_subscribe, snapshot) => snapshot());
  globals(t, { localStorage: {getItem: () => null}, fetch: async (url, init) => {
    calls.push([url, init.headers, JSON.parse(init.body)]);
    return Response.json({enabled:true, installed:true, configured:true, node:true, available:true});
  } });
  const render = fixture(t, () => PluginManager({connection: () => null}));
  for (const [name, url, header, action] of endpoints) {
    const previous = calls.length;
    const button = findProps(render(), p => name === "剪映"
      ? p.children === "启用插件" : p["aria-label"] === "启用插件 " + name);
    button.onClick();
    await nextTurn();
    assert.equal(calls.length, previous + 1);
    const [target, headers, body] = calls.at(-1);
    assert.equal(target, url);
    assert.equal(headers["X-Little-Crew-" + header], "1");
    assert.deepEqual(body, name === "剪映" ? {action} : {action, useLocalPackage:true});
    assert.ok(findProps(render(), p => p["aria-label"]?.replaceAll(" ", "").startsWith("停用" + name)));
  }
  assert.equal(pluginState.size, 4);
});

test("a failed model settings request has an error message and a way to retry", async t => {
  let attempts = 0;
  globals(t, { fetch: async () => ++attempts === 1
    ? Response.json({error: "供应商暂时不可用"}, {status: 503})
    : Response.json({vendors:[], custom:[], models:[], tasks:[], protocols:[]}) });
  const render = fixture(t, ModelApiSettings);
  render();
  await nextTurn();
  const failed = render();
  const html = renderToStaticMarkup(failed);
  assert.match(html, /供应商暂时不可用/);
  assert.match(html, /重试|重新加载|重新读取/);
  findProps(failed, p => /重试|重新加载|重新读取/.test(String(p.children)) && p.onClick).onClick();
  render();
  await nextTurn();
  assert.equal(attempts, 2);
  assert.doesNotMatch(renderToStaticMarkup(render()), /供应商暂时不可用/);
});
test("editing an existing provider keeps its identity separate from creating a new one", async t => {
  const provider = {id:"test-studio", displayName:"Test", models:[], protocol:"openai.chat",
    baseUrl:"https://example.invalid", apiKeyEnv:"TEST_STUDIO_API_KEY"};
  globals(t, { fetch: async () => Response.json({
    vendors:[], custom:[provider], protocols:[{id:"openai.chat"}], models:[], tasks:[],
  }) });
  const render = fixture(t, ModelApiSettings);
  render();
  await nextTurn();
  findProps(render(), p => p.children === "自定义模型 API" && p.role === "tab").onClick();
  findProps(render(), p => p.children === "编辑").onClick();
  const id = findProps(render(), p => p.value === provider.id);
  assert.ok(id.readOnly || id.disabled);
  findProps(render(), p => p.children === "新建供应商").onClick();
  const freshId = findProps(render(), p => p.placeholder?.includes("my-local-llm"));
  assert.equal(freshId.value, "");
  assert.ok(!freshId.disabled && !freshId.readOnly);
  assert.equal(findProps(render(), p => p.placeholder?.includes("TEST_STUDIO_API_KEY")), undefined);
});

test("desktop F11 and maximize use window actions; motion below four pixels is not a drag", async t => {
  const actions = [], moves = [];
  const win = Object.assign(new EventTarget(), { innerWidth: 1000, pywebview: {api:{
    window_action: async action => {actions.push(action); return false;},
    drag_window: async (...args) => {moves.push(args);},
  }}});
  const renderControls = fixture(t, DesktopWindowControls);
  globals(t, {window:win});
  const controls = renderControls();
  findProps(controls, p => p["aria-label"] === "最大化窗口").onClick();
  for (const repeat of [false, true]) win.dispatchEvent(Object.assign(new Event("keydown", {cancelable:true}), {key:"F11",repeat}));
  assert.deepEqual(actions, ["state","maximize","maximize"]);
  const strip = DesktopDragStrip().props;
  const e = {button:0, isPrimary:true, pointerId:42, clientX:250, clientY:18, screenX:500, screenY:120,
    currentTarget:{setPointerCapture(){}}};
  strip.onPointerDown(e);
  strip.onPointerMove({...e,screenX:503});
  assert.equal(moves.length, 0);
  strip.onPointerMove({...e,screenX:505});
  await nextTurn();
  assert.deepEqual(moves, [[505,120,.25,18]]);
});

test("workspace import rolls back quota failures and skips existing projects on retry", t => {
  const data = new Map();
  const key = "lc-workspace-projects:2";
  const storage = { getItem: k => data.get(k) ?? null, setItem(k, v) {
    if (k !== key) throw new Error("storage is full");
    data.set(k, v);
  }, removeItem:k => data.delete(k) };
  globals(t, {localStorage:storage});
  const contents = JSON.stringify({version:1,projects,boards:{beta2:{plan:{edits:{},results:{}}}}});
  assert.throws(() => archive.importWorkspace(contents), /空间不足/);
  assert.equal(data.size,0);
  storage.setItem = (k,v) => data.set(k,v);
  assert.deepEqual(archive.importWorkspace(contents), {imported:2, skipped:0,boards:1});
  assert.deepEqual(archive.importWorkspace(contents), {imported:0, skipped:2,boards:0});
  assert.deepEqual(JSON.parse(archive.exportWorkspace()), JSON.parse(contents));
});

test("work backup preserves season IDs, conversation keys and legacy boards, rejecting invalid memberships", t => {
  const data = new Map();
  globals(t, {localStorage: {getItem: k => data.get(k) ?? null, setItem: (k,v) => data.set(k,v), removeItem:k => data.delete(k)}});
  const work = {id:"work", title:"测试", seasons:[{id:"S01", title:"出发"}, {id:"S02", title:"归来"}],
    episodes:[{id:"old",code:"E01",title:"海上"}, {id:"new",code:"S02-E01",title:"港口",seasonId:"S02"}]};
  const record = { version:1, projects:[work], boards:{old:{sessionId:"old-session"},new:{sessionId:"new-session"}} };
  for (const patch of [{seasonId:"S09"}, {code:"E02"}, {code:"E01"}]) {
    const broken = structuredClone(record);
    Object.assign(broken.projects[0].episodes[1], patch);
    assert.throws(() => archive.importWorkspace(JSON.stringify(broken)));
    assert.equal(data.size,0);
  }
  assert.equal(archive.importWorkspace(JSON.stringify(record)).imported,1);
  assert.deepEqual(JSON.parse(archive.exportWorkspace()),record);
});
