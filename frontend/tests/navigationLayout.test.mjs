import assert from "node:assert/strict";
import test from "node:test";
import { createRequire } from "node:module";
import { build } from "esbuild";
import { renderToStaticMarkup } from "react-dom/server";
import React from "react";
import { fileURLToPath } from "node:url";

test("navigation keeps the primary action separate from task center with any plugin combination", async t => {
  const require = createRequire(import.meta.url);
  const { QueryClient, QueryClientProvider } = require("@tanstack/react-query");
  const bundled = await build({
    entryPoints: [fileURLToPath(new URL("../src/app/AppNavigation.tsx", import.meta.url))],
    bundle: true, write: false, format: "cjs", platform: "node", packages: "external", jsx: "automatic",
    loader: { ".png": "dataurl", ".svg": "dataurl", ".css": "empty" },
  });
  const mod = { exports: {} };
  new Function("module", "exports", "require", bundled.outputFiles[0].text)(mod, mod.exports, require);
  t.mock.method(React, "useSyncExternalStore", (_subscribe, snapshot) => snapshot());
  for (const [name, value] of Object.entries({
    location: new URL("http://localhost/settings"), window: { pywebview: { api: { window_action() {} } } },
    localStorage: { getItem: () => null }, sessionStorage: { getItem: () => null },
  })) {
    const prior = Object.getOwnPropertyDescriptor(globalThis, name);
    Object.defineProperty(globalThis, name, { configurable: true, value });
    t.after(() => prior ? Object.defineProperty(globalThis, name, prior) : delete globalThis[name]);
  }
  for (const flags of [0, 1, 2, 3]) {
    const client = new QueryClient();
    client.setQueryData(["blender-plugin"], { enabled: !!(flags & 1) });
    client.setQueryData(["jianying-installation"], { enabled: !!(flags & 2) });
    client.setQueryData(["openfilm-installation"], { enabled: false });
    const html = renderToStaticMarkup(React.createElement(QueryClientProvider, { client },
      React.createElement(mod.exports.AppNavigation, { actionHostRef: () => {} })));
    const [nav, tools] = html.split("</nav>");
    assert.ok(!nav.includes("任务中心") && tools.includes("任务中心"));
    assert.match(nav, /首页.*工作台.*资产库.*运行.*预演台.*剪辑台.*设置/);
    assert.equal(nav.includes('href="/settings?plugin=blender"'), !(flags & 1));
    assert.equal(nav.includes('href="/workspace/previs"'), !!(flags & 1));
    assert.equal(nav.includes('href="/settings?plugin=editing"'), !(flags & 2));
    assert.equal(nav.includes('href="/workspace/editing"'), !!(flags & 2));
    assert.deepEqual(nav.split('class="app-nav-side"').slice(1).map(side => side.match(/class="app-nav-link"/g).length), [3, 3]);
    assert.equal(nav.match(/资产库/g)?.length, 1);
    assert.match(nav, /app-nav-side.*首页.*工作台.*app-nav-action-slot.*运行.*app-nav-side.*设置/);
    client.clear();
  }
});
