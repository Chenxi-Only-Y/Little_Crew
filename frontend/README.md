# Little Crew 工作台

应用版本 **0.9.0**，同仓库独立构建。后端启动与依赖安装见 [项目 README](../README.md)。

```powershell
npm ci
npm run dev
npm run build
```

开发地址为 [http://127.0.0.1:5173/](http://127.0.0.1:5173/)。Vite 将 `/v1` 与 `/healthz` 转发至本机 Python API 8787。首页、工作台和设置使用同一顶栏，白模节点可进入 `/workspace/previs`。演示页使用 `public/` 中的项目样片。实际生成和外置服务启动均由后端执行。

- [前端架构与交互规范](../docs/23-前端架构与交互规范.md)
- [职业、产物、连线与运行](../docs/24-职业与画布工作流.md)
- [部署与外部服务](../docs/21-部署与外部服务.md)
