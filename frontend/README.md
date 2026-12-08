# Little Crew 工作台

应用版本 **0.9.1**，同仓库独立构建。后端启动与依赖安装见 [项目 README](../README.md)。

```powershell
npm ci
npm run check
npm run dev
npm run build
```

开发地址为 [http://127.0.0.1:5173/](http://127.0.0.1:5173/)。Vite 将 `/v1` 与 `/healthz` 转发至本机 Python API 8787，并放行对仓库根共享契约 `../contracts/` 的读取。工作台位于 `/workspace`，全站底部 AI 球随时可唤醒小导（支持浮动窗与右侧抽屉切换），白模预演和剪辑有独立页面 `/workspace/previs`、`/workspace/editing`。设置位于 `/settings`，首页样片来自 `public/`。实际生成、素材存储、渲染和外置服务启动由后端执行。

- [前端架构与交互规范](../docs/22-前端架构与交互规范.md)
- [文件层次与前后端边界规范](../docs/24-文件层次与前后端边界规范.md)
- [职业、产物、连线与运行](../docs/23-职业与画布工作流.md)
- [模型、参考素材与资产库](../docs/25-模型-参考素材与资产库.md)
- [预演、视频与剪辑](../docs/26-预演-视频与剪辑.md)
- [部署与外部服务](../docs/21-部署与外部服务.md)

