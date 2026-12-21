import type { EditorPreference, useProjectEditor } from "../../shared/api/externalEditors";

export function EditingBackendSelect({ editor, disabled }: { editor: ReturnType<typeof useProjectEditor>; disabled?: boolean }) {
  return <label className="engine-field">剪辑工具
    <select value={editor.choice} disabled={disabled || editor.pending}
      onChange={e => editor.select(e.target.value as EditorPreference)}>
      <option value="auto">跟随设置{editor.choice === "auto" && (editor.pending ? " · 检测中" :
        " · " + ({ openfilm: "OpenFilm", jianying: "剪映", none: "不剪辑" })[editor.value] +
        (editor.value !== "none" && !editor.ready ? "（未启用）" : ""))}</option>
      <option value="openfilm" disabled={!editor.available.openfilm}>OpenFilm{editor.available.openfilm ? "" : " · 未启用"}</option>
      <option value="jianying" disabled={!editor.available.jianying}>剪映专业版{editor.available.jianying ? "" : " · 未启用"}</option>
      <option value="none">不剪辑</option>
    </select>
  </label>;
}
