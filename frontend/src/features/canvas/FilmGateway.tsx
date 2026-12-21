import { useEffect, useState } from "react";
import { filmCommand } from "../../shared/api/externalEditors";
import type { EditorContext } from "./FilmEditor";

type Gateway = { active: boolean; url: string; model: string; alias: string; remaining: number; seconds: number; token?: string };

export function FilmGateway({ context }: { context?: EditorContext }) {
  const [open, setOpen] = useState(false);
  const [model, setModel] = useState("");
  const [limit, setLimit] = useState(5);
  const [session, setSession] = useState<Gateway>();
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    if (!open || busy) return;
    let live = true;
    async function load() {
      try {
        const state = await filmCommand<Gateway>({ action: "gateway_status" });
        if (live) setSession(old => state.active && old?.url === state.url ? { ...state, token: old.token } : state);
      } catch { if (live) setNote("暂时无法读取网关状态。"); }
    }
    void load();
    const timer = setInterval(load, 5000);
    return () => { live = false; clearInterval(timer); };
  }, [open, busy]);
  async function change(start: boolean) {
    setBusy(true); setNote("");
    try {
      setSession(await filmCommand<Gateway>({ action: start ? "gateway_open" : "gateway_close",
        model, maxCalls: limit, confirmModelUse: start }));
    } catch (e) { setNote(e instanceof Error ? e.message : "网关状态未更新。"); }
    finally { setBusy(false); }
  }
  return <details onToggle={e => setOpen(e.currentTarget.open)}>
    <summary>OpenFilm 自有密钥 · 本机网关</summary>
    <div className="film-agent-body">
      <p>供 OpenFilm 聊天框咨询剪辑。自动精剪使用独立连接，无需在这里开通。</p>
      {session?.active ? <>
        <strong>{session.model} · 剩余 {session.remaining} 次 · {Math.ceil(session.seconds / 60)} 分钟</strong>
        <label>API 格式 · OpenAI Responses<input readOnly aria-label="网关地址" value={session.url} onFocus={e => e.target.select()}/></label>
        <label>模型<input readOnly value={session.alias} onFocus={e => e.target.select()}/></label>
        {session.token ? <button onClick={() => void navigator.clipboard.writeText(session.token!)
          .then(() => setNote("已复制专用令牌，请粘贴到 OpenFilm 的 API 密钥栏。"))
          .catch(() => setNote("无法访问剪贴板，请允许复制。"))}>复制临时令牌</button> : <p>如需新令牌，请先关闭再开启。</p>}
        <button disabled={busy} onClick={() => void change(false)}>关闭并撤销令牌</button>
      </> : <>
        <label>上游模型<select value={model} disabled={busy} onChange={e => setModel(e.target.value)}>
          <option value="">选择剪辑师模型</option>
          {context?.models.map(m => <option key={m.id} value={m.id} disabled={!m.configured}>{m.title}</option>)}
        </select></label>
        <label>本次最多调用<select value={limit} disabled={busy} onChange={e => setLimit(Number(e.target.value))}>
          {[1, 5, 10, 20].map(n => <option key={n} value={n}>{n} 次</option>)}
        </select></label>
        <p>15 分钟内有效，关闭面板后仍可用。连接测试和聊天可能将文本与图片发送给供应商并计费。此入口不执行电脑命令。</p>
        <button disabled={busy || !session || !model} onClick={() => void change(true)}>确认开启 · 最多 {limit} 次</button>
      </>}
      {note && <p role="status">{note}</p>}
    </div>
  </details>;
}
