import { useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AudioLines, Download, FileText, ImagePlus, Search, Trash2 } from "lucide-react";
import { listSeriesAssets, preferSeriesCharacter, readJson, saveSeriesCharacter, seriesAssetsKey, seriesAssetsUrl,
  seriesCharactersKey, updateSeriesAssets, uploadWorkflowFrame,
  type AssetEntry, type AssetKind, type NodeWorkflowResult, type SeriesAsset, type SeriesCharacter } from "../../shared/api/client";
import { MediaPreview } from "../../shared/media/MediaPreview";
import { Button, Modal } from "../../shared/ui/primitives";
import { dependencyLabel } from "../crew/dependencies";
import { enginePlanStorageKey, type EnginePlan } from "./enginePlan";
import { readCanvasDrafts, type PrevisSession } from "./graphDraft";
import "./seriesCharacterLibrary.css";

export type SeriesContext = { key: string; title: string; style?: string; episodes: { id: string; code: string }[] };
type AssetPick = {
  kinds: AssetKind[];
  onUse: (asset: SeriesAsset) => string | void;
  onCharacter?: (asset: SeriesCharacter, mode: "reuse" | "revise") => void;
  onToggleCharacter?: (asset: SeriesCharacter) => void;
  selection?: string[];
  selectionLimit?: number;
};

const kinds: Record<AssetKind, string> = { image: "图片", video: "视频", audio: "音频", document: "文档" };

async function loadLibrary(series: SeriesContext) {
  const migratedKey = "lc-series-assets:1:" + series.key;
  if (!localStorage.getItem(migratedKey)) {
    const canvases = readCanvasDrafts();
    for (const episode of series.episodes) {
      const raw = localStorage.getItem(enginePlanStorageKey(episode.id));
      let draft: { plan?: EnginePlan; results?: NodeWorkflowResult["nodes"]; previsSessions?: Record<string, PrevisSession> } | undefined;
      try { if (raw) draft = JSON.parse(raw); } catch { /* A corrupt draft has no recoverable outputs. */ }
      const canvas = canvases[episode.id];
      const titles = new Map(draft?.plan?.nodes.map(node => [node.id, node.title]));
      const entries: AssetEntry[] = Object.entries({ ...canvas?.workflowRun?.result.nodes, ...draft?.results })
        .flatMap(([id, row]) => row.status === "ready" && row.type && row.value != null
          ? [{ title: titles.get(id) ?? dependencyLabel(row.type), type: row.type, value: row.value }] : []);
      const sessions = [...Object.values(draft?.previsSessions ?? {}), ...Object.values(canvas?.configs ?? {}).flatMap(config => config.previs ?? [])];
      for (const config of Object.values(canvas?.configs ?? {})) {
        for (const version of config.versions ?? []) {
          if (version.media.image?.startsWith("/v1/canvas-images/")) {
            entries.push({ title: (version.media.alt || "画布出图").slice(0, 240), type: "canvas.image", value: version.media });
          }
        }
      }
      for (const session of sessions) {
        for (const { media } of Object.values(session.previews ?? {})) {
          entries.push({ title: `白模预演 · ${media.shotId}`, type: "previs.preview", value: media });
        }
      }
      for (let offset = 0; offset < entries.length; offset += 20) {
        await updateSeriesAssets({ seriesKey: series.key, episode: episode.code, entries: entries.slice(offset, offset + 20) });
      }
    }
    localStorage.setItem(migratedKey, "1");
  }
  return listSeriesAssets(series.key);
}

export function SeriesAssetLibrary({ series, episode, onClose, pick }: {
  series: SeriesContext; episode: string; onClose: () => void; pick?: AssetPick;
}) {
  const client = useQueryClient();
  const key = seriesAssetsKey(series.key);
  const query = useQuery({ queryKey: key, queryFn: () => loadLibrary(series), retry: false });
  const types = pick?.kinds ?? Object.keys(kinds) as AssetKind[];
  const [kind, setKind] = useState<AssetKind>(types[0] ?? "image");
  const [search, setSearch] = useState("");
  const [notice, setNotice] = useState("");
  const [pickError, setPickError] = useState("");
  const [importing, setImporting] = useState(false);
  const [deleting, setDeleting] = useState<{ id: string; title: string }>();
  const [viewing, setViewing] = useState<SeriesAsset>();
  const documentUrl = viewing ? `${seriesAssetsUrl(series.key)}/${viewing.id}` : "";
  const document = useQuery({ queryKey: ["series-asset-document", documentUrl], enabled: !!documentUrl,
    queryFn: () => readJson<{ value: unknown }>(documentUrl), retry: false });
  const invalidate = () => Promise.all([
    client.invalidateQueries({ queryKey: key }), client.invalidateQueries({ queryKey: seriesCharactersKey(series.key) }),
  ]);
  const save = useMutation({
    mutationFn: async (form: FormData) => {
      const file = form.get("image");
      if (!(file instanceof File) || !file.size) throw new Error("请选择一张角色参考图。");
      const { frame } = await uploadWorkflowFrame(file);
      return saveSeriesCharacter(series.key, {
        image: frame, episode, label: String(form.get("label") ?? ""),
        sheet: {
          name: String(form.get("name") ?? ""),
          aliases: String(form.get("aliases") ?? "").split(/[，,、]/).map(value => value.trim()).filter(Boolean),
          promptFragment: String(form.get("appearance") ?? ""),
        },
      });
    },
    onSuccess: async ({ asset }) => {
      await invalidate();
      setKind("image");
      setSearch("");
      setImporting(false);
      setNotice(`已入库 · ${asset.sheet.name} · ${asset.label}`);
    },
  });
  const preferred = useMutation({
    mutationFn: (asset: SeriesCharacter) => preferSeriesCharacter(series.key, asset.id),
    onSuccess: async (_, asset) => {
      await invalidate();
      setNotice(`已设为默认定妆 · ${asset.sheet.name} · ${asset.label}`);
    },
  });
  const remove = useMutation({
    mutationFn: (id: string) => updateSeriesAssets({ seriesKey: series.key, removeId: id }),
    onSuccess: async () => {
      await invalidate();
      setDeleting(undefined);
      setNotice("已从资产库删除");
    },
  });
  const term = search.trim().toLocaleLowerCase();
  const matches = (values: string[]) => values.some(value => value.toLocaleLowerCase().includes(term));
  const assets = (query.data?.assets ?? []).filter(asset => asset.kind === kind &&
    matches([asset.title, asset.episode, dependencyLabel(asset.type)]));
  const characters = kind === "image" ? (query.data?.characters ?? []).filter(asset =>
    matches([asset.sheet.name, asset.label, asset.episode, ...(asset.sheet.aliases ?? [])])) : [];
  const pending = save.isPending || preferred.isPending || remove.isPending;
  const error = save.error?.message || preferred.error?.message || pickError;
  const removeButton = (id: string, title: string) => <Button type="button" variant="ghost" className="series-asset-icon"
    aria-label={`删除${title}`} title="从资产库删除" disabled={pending} onClick={() => { remove.reset(); setDeleting({ id, title }); }}>
    <Trash2 size={15} />
  </Button>;
  const pickAsset = (asset: SeriesAsset) => setPickError(pick?.onUse(asset) || "");

  function importAsset(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setNotice("");
    save.mutate(new FormData(event.currentTarget));
  }

  return <Modal open onOpenChange={open => { if (!open && !pending) onClose(); }}
    title={pick ? "从资产库添加" : "资产库"} description={series.title} className="series-library-dialog">
    <div className="series-library-body">
      <div className="series-library-toolbar">
        <div className="series-library-types" role="group" aria-label="资产分类">
          {types.map(type => <button type="button" key={type} aria-pressed={kind === type}
            onClick={() => { setKind(type); setViewing(undefined); setPickError(""); }}>{kinds[type]}</button>)}
        </div>
        <label className="series-library-search"><Search size={16} />
          <input type="search" aria-label="搜索资产" placeholder="搜索名称或集号"
            value={search} onChange={event => { setSearch(event.target.value); setViewing(undefined); }} />
        </label>
        {!pick && kind === "image" && <Button type="button" onClick={() => { save.reset(); setImporting(value => !value); }}
          disabled={pending} aria-expanded={importing}><ImagePlus size={16} />{importing ? "收起导入" : "导入定妆"}</Button>}
      </div>
      {kind === "image" && importing && <form className="series-library-form" onSubmit={importAsset}>
        <label>角色名<input name="name" maxLength={80} required /></label>
        <label>造型名<input name="label" maxLength={80} placeholder="例如 雨夜外套" /></label>
        <label>别名<input name="aliases" placeholder="用逗号分隔" /></label>
        <label>参考图<input name="image" type="file" accept="image/png,image/jpeg,image/webp" required /></label>
        <label className="series-library-form-wide">外观描述<textarea name="appearance" rows={2} maxLength={4000} /></label>
        <div className="series-library-form-wide form-actions">
          <Button type="submit" variant="primary" disabled={pending}>{save.isPending ? "正在入库…" : "存入资产库"}</Button>
        </div>
      </form>}
      {notice && <p role="status" className="series-library-hint">{notice}</p>}
      {error && <p className="form-error" role="alert">{error}</p>}
      {viewing ? <section className="series-asset-document" aria-label={viewing.title}>
        <div className="series-library-card-actions">
          <Button type="button" onClick={() => setViewing(undefined)}>返回</Button>
          <a className="button button--ghost" download={`${viewing.title}.json`} href={documentUrl}><Download size={14} />下载</a>
        </div>
        <strong>{viewing.title}</strong>
        {document.isPending ? <p role="status">正在读取…</p> : document.error ? <p role="alert">{document.error.message}</p>
          : <pre>{typeof document.data?.value === "string" ? document.data.value : JSON.stringify(document.data?.value, null, 2)}</pre>}
      </section> : query.isPending ? <p role="status">正在读取资产库…</p> : query.error ? <div>
        <p className="form-error" role="alert">{query.error.message}</p>
        <Button type="button" onClick={() => void query.refetch()}>重试</Button>
      </div> : !assets.length && !characters.length ? <p className="series-library-empty">
        {term ? "未找到匹配的资产。" : `暂无${kinds[kind]}。`}
      </p> : <ul className="series-library-grid">
        {characters.map(asset => {
          const title = `${asset.sheet.name} · ${asset.label}`;
          const chosen = pick?.selection?.includes(asset.id) ?? false;
          return <li className="series-library-card" key={asset.id}>
            <a className="series-library-image" href={asset.image} target="_blank" rel="noreferrer" aria-label={`查看${title}`}>
              <img src={asset.image} alt={title} loading="lazy" />
            </a>
            <div className="series-library-card-details">
              <div className="series-library-card-heading"><strong title={title}>{title}</strong>{asset.preferred && <small>默认定妆</small>}</div>
              <p>{asset.episode} · 角色参考图</p>
              <div className="series-library-card-actions">
                {pick?.onCharacter ? <>
                  <Button type="button" onClick={() => pick.onCharacter!(asset, "reuse")}>直接复用</Button>
                  <Button type="button" onClick={() => pick.onCharacter!(asset, "revise")}>用作改图参考</Button>
                </> : pick?.onToggleCharacter ? <Button type="button" aria-pressed={chosen}
                  disabled={!chosen && (pick.selection?.length ?? 0) >= (pick.selectionLimit ?? 0)}
                  onClick={() => pick.onToggleCharacter!(asset)}>{chosen ? "已添加 · 移除" : "添加参考图"}</Button>
                  : pick ? <Button type="button" onClick={() => pickAsset({ ...asset, kind: "image", title, type: "character.anchor_set",
                    url: asset.image, createdAt: 0 })}>添加参考图</Button>
                  : <>
                    {!asset.preferred && <Button type="button" variant="ghost" disabled={pending}
                      onClick={() => preferred.mutate(asset)}>设为默认定妆</Button>}
                    {removeButton(asset.id, title)}
                  </>}
              </div>
            </div>
          </li>;
        })}
        {assets.map(asset => {
          const url = asset.format === "blend" ? `${seriesAssetsUrl(series.key)}/${asset.id}/project.blend` : asset.url;
          return <li className="series-library-card" key={asset.id}>
            <div className="series-asset-preview">
              {asset.kind === "image" ? <a className="series-library-image" href={url} target="_blank" rel="noreferrer">
                <img src={url} alt={asset.title} loading="lazy" /></a>
                : asset.kind === "video" ? <MediaPreview media={{ image: asset.poster, video: url, alt: asset.title }} />
                : asset.kind === "audio" ? <div className="series-asset-placeholder"><AudioLines size={26} />
                  <audio src={url} controls preload="none" aria-label={asset.title} /></div>
                : <div className="series-asset-placeholder"><FileText size={28} />{asset.format === "blend" && <small>.blend</small>}</div>}
            </div>
            <div className="series-library-card-details">
              <div className="series-library-card-heading"><strong title={asset.title}>{asset.title}</strong></div>
              <p>{asset.episode} · {asset.type === "previs.preview" ? "白模预演" : asset.format === "blend" ? "Blender 工程" : dependencyLabel(asset.type)}</p>
              <div className="series-library-card-actions">
                {pick ? <Button type="button" onClick={() => pickAsset(asset)}>添加{kinds[kind]}</Button> : <>
                  {url ? <a className="button button--ghost series-asset-icon" href={url} download
                    title="下载" aria-label={`下载${asset.title}`}><Download size={15} /></a>
                    : <Button type="button" variant="ghost" onClick={() => setViewing(asset)}>查看文档</Button>}
                  {removeButton(asset.id, asset.title)}
                </>}
              </div>
            </div>
          </li>;
        })}
      </ul>}
      {pick && <div className="form-actions"><Button type="button" variant="primary" onClick={onClose}>完成</Button></div>}
    </div>
    {deleting && <Modal open onOpenChange={open => { if (!open && !remove.isPending) setDeleting(undefined); }}
      title="删除资产？" description={`从库中移除「${deleting.title}」。画布上已有的产物和引用仍然可用。`}>
      <div className="run-form">
        {remove.error && <p className="form-error" role="alert">{remove.error.message}</p>}
        <div className="form-actions">
          <Button type="button" variant="ghost" disabled={remove.isPending} onClick={() => setDeleting(undefined)}>取消</Button>
          <Button type="button" variant="primary" disabled={remove.isPending}
            onClick={() => remove.mutate(deleting.id)}>{remove.isPending ? "正在删除…" : "确认删除"}</Button>
        </div>
      </div>
    </Modal>}
  </Modal>;
}
