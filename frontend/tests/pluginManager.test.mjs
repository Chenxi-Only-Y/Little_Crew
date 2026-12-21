import assert from "node:assert/strict";
import test from "node:test";
import { createRequire } from "node:module";
import { build } from "esbuild";
import { renderToStaticMarkup } from "react-dom/server";
import React from "react";
import { fileURLToPath } from "node:url";

test("settings render both editors and distinguish install, repair, enable and connection", async t => {
  const require = createRequire(import.meta.url);
  const { QueryClient, QueryClientProvider } = require("@tanstack/react-query");
  const bundled = await build({
    entryPoints: [fileURLToPath(new URL("../src/app/settings/PluginManager.tsx", import.meta.url))],
    bundle: true, write: false, format: "cjs", platform: "node", packages: "external", jsx: "automatic",
    loader: { ".png": "dataurl", ".svg": "dataurl", ".css": "empty" },
  });
  const mod = { exports: {} };
  new Function("module", "exports", "require", bundled.outputFiles[0].text)(mod, mod.exports, require);
  t.mock.method(React, "useSyncExternalStore", (_subscribe, snapshot) => snapshot());
  const prior = Object.getOwnPropertyDescriptor(globalThis, "localStorage");
  Object.defineProperty(globalThis, "localStorage", { configurable: true, value: { getItem: () => null } });
  t.after(() => prior ? Object.defineProperty(globalThis, "localStorage", prior) : delete globalThis.localStorage);
  for (const [state, label] of [
    [{}, "安装并启用"], [{ damaged: true }, "重新安装并启用"], [{ installed: true }, "启用插件"],
    [{ installed: true, configured: true, enabled: true }, "启动并测试"],
    [{ installed: true, configured: true, enabled: true, connected: true }, "已连接"],
    [{ node: false }, "需要 Node.js"],
  ]) {
    const client = new QueryClient();
    for (const key of ["openfilm-installation", "blender-plugin", "comfy-plugin"]) {
      client.setQueryData([key], { available: true, localPackage: true, programAvailable: true, installed: false, enabled: false });
    }
    client.setQueryData(["jianying-installation"], { node: true, ...state, available: true, version: "0.8.118" });
    const html = renderToStaticMarkup(React.createElement(QueryClientProvider, { client },
      React.createElement(mod.exports.PluginManager, { connection: () => null })));
    const tiles = html.match(/<article[\s\S]*?<\/article>/g);
    assert.equal(tiles.length, 4);
    assert.ok(tiles[0].includes("剪映 MCP") && tiles[0].includes(label));
    assert.match(tiles[0], /<img[^>]*src="data:image\/png;base64,/);
    assert.ok(tiles[1].includes("OpenFilm") && html.includes("默认剪辑工具"));
    for (const tile of tiles.slice(1)) {
      assert.match(tile, /程序已安装 · 插件待启用/);
      assert.match(tile, /启用插件/);
      assert.doesNotMatch(tile, /未安装|导入插件包/);
    }
    client.clear();
  }
});
