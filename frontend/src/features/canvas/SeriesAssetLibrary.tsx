import { createPortal } from "react-dom";
import { Scissors, PanelLeft, Expand, GripVertical } from "lucide-react";
import { ClipAsset } from "./ClipAsset";
import { startAssetDrag, finishAssetDrag } from "./assetDrag";
import { useMemo, useRef, useState, type ClipboardEvent as ReactClipboardEvent, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AudioLines, ClipboardPaste, Copy, Download, FileText, Film, History, Share2, Star, Upload, Image as ImageIcon, ImagePlus, Pencil, Search, Trash2, X } from "lucide-react";
import { importSeriesMedia, listSharedMedia, listSeriesAssets, preferSeriesCharacter, readJson, saveSeriesCharacter, seriesAssetsKey, seriesAssetsUrl,
  seriesCharactersKey, updateSeriesAssets, uploadWorkflowFrame,
  type AssetEntry, type AssetKind, type NodeWorkflowResult, type SeriesAsset, type SeriesCharacter } from "../../shared/api/client";
import { MediaPreview } from "../../shared/media/MediaPreview";
import { Button, Modal } from "../../shared/ui/primitives";
import { dependencyLabel } from "../crew/dependencies";
import { enginePlanStorageKey, type EnginePlan } from "./enginePlan";
import { readCanvasDrafts } from "./graphDraft";
import { familyOf, libraryIndex, revisionOf, type LibraryItem } from "./assetCollection";
import "./seriesCharacterLibrary.css";
import { mediaLink } from "../../shared/webUrl";
import { seasonCodes } from "../../app/workspace/seasons";

export type SeriesContext = { key: string; title: string; style?: string; workspaceRoot?: string; workspaceLayout?: "work";
  season?: import("../../app/workspace/seasons").Season; index?: ReturnType<typeof import("../../app/workspace/seasons").workIndex>;
  episodes: { id: string; code: string; seasonId?: string }[] };
type AssetPick = {
  kinds: AssetKind[];
  adoptType?: string;
  onAdopt?: (asset: SeriesAsset) => string | void;
  onUse: (asset: SeriesAsset) => string | void;
  onCharacter?: (asset: SeriesCharacter, mode: "reuse" | "revise") => void;
  onToggleCharacter?: (asset: SeriesCharacter) => void;
  selection?: string[];
  selectionLimit?: number;
};

const kinds: Record<AssetKind, string> = { image: "图片", video: "视频", audio: "音频", document: "文档" };
const kindIcons = { image: ImageIcon, video: Film, audio: AudioLines, document: FileText };
const sharedAssetTypes = new Set(["character.anchor_set", "scene.image", "prop.image"]);

function assetCategory(type: string) {
  if (type.startsWith("character.")) return "character";
  if (type.startsWith("scene.")) return "scene";
  if (type.startsWith("prop.")) return "prop";
  if (type.startsWith("previs.")) return "previs";
  if (type.startsWith("shot.")) return "shot";
  if (type === "episode.master") return "master";
  if (type.startsWith("canvas.")) return "manual";
  return "other";
}
const categoryLabels: Record<string, string> = {
  all: "全部", character: "角色", scene: "场景", prop: "道具", previs: "白模",
  shot: "镜头", master: "成片", manual: "手动", other: "其他",
};

async function loadLibrary(series: SeriesContext) {
  const migratedKey = "lc-series-assets:1:" + series.key;
  if (!localStorage.getItem(migratedKey)) {
    const canvases = readCanvasDrafts();
    for (const episode of series.episodes) {
      const raw = localStorage.getItem(enginePlanStorageKey(episode.id));
      let draft: { plan?: EnginePlan; results?: NodeWorkflowResult["nodes"] } | undefined;
      try { if (raw) draft = JSON.parse(raw); } catch { /* A corrupt draft has no recoverable outputs. */ }
      const canvas = canvases[episode.id];
      const titles = new Map(Array.isArray(draft?.plan?.nodes) ? draft.plan.nodes.filter(Boolean).map(node => [node.id, node.title] as const) : []);
      const entries: AssetEntry[] = Object.entries({ ...canvas?.workflowRun?.result.nodes, ...draft?.results })
        .flatMap(([id, row]) => row?.status === "ready" && row.type && row.value != null && sharedAssetTypes.has(row.type)
          ? [{ title: titles.get(id) ?? dependencyLabel(row.type), type: row.type, value: row.value }] : []);
      for (let offset = 0; offset < entries.length; offset += 20) {
        await updateSeriesAssets({ seriesKey: series.key, episode: episode.code, entries: entries.slice(offset, offset + 20) });
      }
    }
    try { localStorage.setItem(migratedKey, "1"); } catch { /* The server already holds the assets. */ }
  }
  return listSeriesAssets(series.key);
}

export function SeriesAssetLibrary({ series, episode, onClose, pick, canvas = false }: {
  series: SeriesContext; episode: string; onClose: () => void; pick?: AssetPick; canvas?: boolean;
}) {
  const client = useQueryClient();
  const key = seriesAssetsKey(series.key);
  const query = useQuery({ queryKey: key, queryFn: () => loadLibrary(series), retry: false });
  const types = pick?.kinds ?? Object.keys(kinds) as AssetKind[];
  const [kind, setKind] = useState<AssetKind>(types[0] ?? "image");
  const [category, setCategory] = useState("all");
  const [search, setSearch] = useState("");
  const [scope, setScope] = useState<"series" | "season" | "episode" | "favorites" | "shared">("series");
  const shared = scope === "shared";
  const [sharing, setSharing] = useState<LibraryItem>();
  const commons = useQuery({ queryKey: ["local-shared-media", series.key], queryFn: () => listSharedMedia(series.key),
    enabled: shared, retry: false });
  const visible = shared ? commons : query;
  const [docked, setDocked] = useState(false);
  const dock = canvas && docked && !pick;
  const [clip, setClip] = useState<SeriesAsset>();
  const [detail, setDetail] = useState<LibraryItem>();
  const fileInput = useRef<HTMLInputElement>(null);
  const versionTarget = useRef<SeriesAsset | undefined>(undefined);
  const [notice, setNotice] = useState("");
  const [pickError, setPickError] = useState("");
  const [importing, setImporting] = useState(false);
  const [deleting, setDeleting] = useState<{ id: string; title: string }>();
  const [viewing, setViewing] = useState<SeriesAsset>();
  const [preview, setPreview] = useState<{ kind: "asset"; asset: SeriesAsset } | { kind: "character"; asset: SeriesCharacter }>();
  const [renameTarget, setRenameTarget] = useState<SeriesAsset>();
  const [renameValue, setRenameValue] = useState("");
  const [pasting, setPasting] = useState(false);
  const documentUrl = viewing ? `${seriesAssetsUrl(series.key)}/${viewing.id}` : "";
  const document = useQuery({ queryKey: ["series-asset-document", documentUrl], enabled: !!documentUrl,
    queryFn: () => readJson<{ value: unknown }>(documentUrl), retry: false });
  const documentText = typeof document.data?.value === "string" ? document.data.value : JSON.stringify(document.data?.value, null, 2);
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
      setCategory("all");
      setSearch("");
      setImporting(false);
      setScope("series");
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
  const refreshShared = () => client.invalidateQueries({ queryKey: ["local-shared-media"] });
  const transfer = useMutation({
    mutationFn: ({ id, take }: { id: string; take: boolean }) => updateSeriesAssets(take
      ? { seriesKey: series.key, takeId: id, episode } : { seriesKey: series.key, shareId: id }),
    onSuccess: async (result, { take }) => {
      await (take ? invalidate() : refreshShared());
      setSharing(undefined);
      setNotice(take ? (result.duplicate ? "本系列已收录该素材" : "已存入本系列")
        : (result.duplicate ? "本机公共库已收录该素材" : "已共享到本机公共库"));
    },
  });
  const remove = useMutation({
    mutationFn: (id: string) => updateSeriesAssets(shared
      ? { seriesKey: series.key, removeSharedId: id } : { seriesKey: series.key, removeId: id }),
    onSuccess: async () => {
      await (shared ? refreshShared() : invalidate());
      setDeleting(undefined);
      setNotice("已从资产库删除");
    },
  });
  const rename = useMutation({
    mutationFn: ({ id, title }: { id: string; title: string }) =>
      updateSeriesAssets({ seriesKey: series.key, renameId: id, title }),
    onSuccess: async () => {
      await invalidate();
      setRenameTarget(undefined);
      setNotice("已重命名");
    },
  });
  const favorite = useMutation({
    mutationFn: (item: LibraryItem) => updateSeriesAssets({ seriesKey: series.key, favoriteId: item.id, favorite: !item.favorite }),
    onSuccess: invalidate,
  });
  const term = search.trim().toLocaleLowerCase();
  const matches = (values: string[]) => values.some(value => value.toLocaleLowerCase().includes(term));
  const catalog = useMemo(() => {
    const drafts = series.episodes.flatMap(({ id, code }) => {
      try {
        const draft = JSON.parse(localStorage.getItem(enginePlanStorageKey(id)) ?? "null");
        return draft ? [{ episode: code, draft }] : [];
      } catch { return []; }
    });
    return libraryIndex([...(query.data?.assets ?? []), ...(query.data?.characters ?? [])], drafts);
  }, [series.episodes, query.data]);
  const codes = scope === "season" ? seasonCodes(series.episodes, episode) : new Set([episode]);
  const inScope = (item: LibraryItem) => scope === "series" || (scope === "favorites" ? item.favorite
    : codes.has(item.episode) || catalog.uses.get(item.id)?.some(link => codes.has(link.episode)));
  const allAssets = shared ? commons.data?.assets ?? [] : (query.data?.assets ?? []).filter(inScope);
  const allCharacters = shared ? [] : (query.data?.characters ?? []).filter(inScope);
  const versions = detail ? catalog.families.get(familyOf(detail)) ?? [] : [];
  const KindIcon = kindIcons[kind];
  const categories = ["all", ...Array.from(new Set([
    ...(kind === "image" && allCharacters.length ? ["character"] : []),
    ...allAssets.filter(asset => asset.kind === kind).map(asset => assetCategory(asset.type)),
  ]))];
  const currentCategory = categories.includes(category) ? category : "all";
  const inCategory = (type: string) => currentCategory === "all" || assetCategory(type) === currentCategory;
  const assets = allAssets.filter(asset => asset.kind === kind && inCategory(asset.type) &&
    matches([asset.title, asset.episode, dependencyLabel(asset.type)]));
  const characters = kind === "image" && (currentCategory === "all" || currentCategory === "character")
    ? allCharacters.filter(asset => matches([asset.sheet.name, asset.label, asset.episode, ...(asset.sheet.aliases ?? [])])) : [];
  const pending = save.isPending || preferred.isPending || remove.isPending || favorite.isPending || transfer.isPending || pasting;
  const error = save.error?.message || preferred.error?.message || favorite.error?.message || (!sharing && transfer.error?.message) || pickError;
  const removeButton = (id: string, title: string) => <Button type="button" variant="ghost" className="series-asset-icon"
    aria-label={`删除${title}`} title="从资产库删除" disabled={pending} onClick={() => { remove.reset(); setDeleting({ id, title }); }}>
    <Trash2 size={15} />
  </Button>;
  const pickAsset = (asset: SeriesAsset) => setPickError(pick?.onUse(asset) || "");
  const itemTitle = (item: SeriesAsset | SeriesCharacter) => "kind" in item ? item.title : `${item.sheet.name} · ${item.label}`;
  const itemUrl = (item: SeriesAsset | SeriesCharacter) => "kind" in item
    ? (item.format === "blend" ? `${seriesAssetsUrl(series.key)}/${item.id}/project.blend` : item.url ?? `${seriesAssetsUrl(series.key)}/${item.id}`)
    : item.image;

  async function copyItem(item: SeriesAsset | SeriesCharacter) {
    const url = itemUrl(item);
    if (!url) { setNotice("这个条目没有可复制的地址"); return; }
    try {
      const link = mediaLink(url);
      if (!link) { setNotice("无效的素材地址"); return; }
      const absolute = new URL(link, location.origin).href;
      if (!("kind" in item) || item.kind === "image") {
        const response = await fetch(absolute);
        const blob = await response.blob();
        if (typeof ClipboardItem !== "undefined" && navigator.clipboard?.write) {
          await navigator.clipboard.write([new ClipboardItem({ [blob.type || "image/png"]: blob })]);
          setNotice(`已复制图片：${itemTitle(item)}`);
          return;
        }
      }
      await navigator.clipboard.writeText(absolute);
      setNotice(`已复制链接：${itemTitle(item)}`);
    } catch {
      setNotice("复制失败，请检查系统剪贴板权限。");
    }
  }

  function chooseFiles(source?: SeriesAsset) {
    const el = fileInput.current;
    if (!el) return;
    versionTarget.current = source;
    el.value = "";
    el.multiple = !source;
    const accept = { image: "image/png,image/jpeg,image/webp", video: "video/mp4", audio: "audio/wav,.wav", document: "" };
    el.accept = source ? accept[source.kind] : types.map(type => accept[type]).filter(Boolean).join(",");
    el.click();
  }

  async function addFiles(files: File[], source?: SeriesAsset) {
    if (!files.length || pending) return;
    if (shared) { setNotice("请先导入本系列，再选择要共享的素材。"); return; }
    setPasting(true);
    setPickError("");
    let added = 0, duplicates = 0;
    const failures: string[] = [];
    try {
      for (const file of files) {
        const target: AssetKind | undefined = file.type.startsWith("image/") ? "image"
          : file.type.startsWith("video/") ? "video" : file.type.startsWith("audio/") ? "audio" : undefined;
        if (!target || !types.includes(target) || (source && target !== source.kind)) {
          failures.push(file.name + " 类型不匹配");
          continue;
        }
        setNotice("正在导入 " + file.name);
        try {
          const result = await importSeriesMedia({ seriesKey: series.key, episode }, file, source?.id);
          if (result.duplicate) duplicates++;
          else added++;
          setKind(target);
        } catch (e) { failures.push(file.name + " · " + (e instanceof Error ? e.message : "导入失败")); }
      }
      if (added || duplicates) {
        setScope("series"); setCategory("all"); setSearch(""); setViewing(undefined);
        await invalidate();
      }
      setNotice([added ? "已导入 " + added + " 项" : "", duplicates ? "已跳过重复文件 " + duplicates + " 项" : "",
        ...failures].filter(Boolean).join(" · "));
    } finally { setPasting(false); }
  }

  async function pasteFromClipboard() {
    try {
      const items = await navigator.clipboard.read();
      const files: File[] = [];
      for (const item of items) {
        const type = item.types.find(value => /^(image\/(png|jpeg|webp)|video\/mp4|audio\/(wav|x-wav))$/.test(value));
        if (type) files.push(new File([await item.getType(type)], "粘贴素材." + type.split("/")[1], { type }));
      }
      if (files.length) await addFiles(files);
      else setNotice("剪贴板里没有可用的图片、MP4 或 WAV 文件。");
    } catch { setNotice("无法读取剪贴板，请按 Ctrl+V 或选择导入文件。"); }
  }

  function handlePaste(event: ReactClipboardEvent<HTMLDivElement>) {
    if ((event.target as HTMLElement).closest("input, textarea") || !event.clipboardData.files.length) return;
    event.preventDefault();
    event.stopPropagation();
    void addFiles([...event.clipboardData.files]);
  }

  function assetTools(item: LibraryItem) {
    if (shared) return <Button type="button" variant="ghost" disabled={pending}
      onClick={() => transfer.mutate({ id: item.id, take: true })}>存入本系列</Button>;
    const count = catalog.families.get(familyOf(item))?.length ?? 1;
    const usage = catalog.uses.get(item.id)?.length ?? 0;
    return <div className="series-version-tools">
      <button type="button" onClick={() => setDetail(item)} title="版本与画布引用" aria-label={"查看版本与引用 " + itemTitle(item)}>
        <History size={14} />v{revisionOf(item)}{count > 1 && " · 共 " + count + " 版"} · {usage} 处引用
      </button>
      {!pick && (!("kind" in item) || item.kind !== "document") &&
        <button type="button" title="共享到本机公共库" aria-label={"共享 " + itemTitle(item)} disabled={pending}
          onClick={() => { transfer.reset(); setSharing(item); }}><Share2 size={15} /></button>}
      <button type="button" aria-pressed={!!item.favorite} disabled={pending} title={item.favorite ? "取消收藏" : "收藏"}
        aria-label={(item.favorite ? "取消收藏 " : "收藏 ") + itemTitle(item)} onClick={() => favorite.mutate(item)}>
        <Star size={15} fill={item.favorite ? "currentColor" : "none"} />
      </button>
    </div>;
  }

  function openRename(asset: SeriesAsset) {
    rename.reset();
    setRenameTarget(asset);
    setRenameValue(asset.title);
  }

  function importAsset(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setNotice("");
    save.mutate(new FormData(event.currentTarget));
  }

  function dragProps(item: LibraryItem) {
    if (!dock || ("kind" in item && (item.kind === "document" || !item.url))) return {};
    return { draggable: true, onDragStart: (event: React.DragEvent) => {
      startAssetDrag(event.dataTransfer, "kind" in item
        ? { series: series.key, type: item.type, kind: item.kind, title: item.title, url: item.url }
        : { series: series.key, type: "character.anchor_set", kind: "image", title: item.sheet.name,
          characterId: item.id, url: item.image });
    }, onDragEnd: finishAssetDrag };
  }
  const body = <>
    <div className="series-library-body" onPaste={handlePaste}
      onDragOver={e => { if (e.dataTransfer.types.includes("Files")) e.preventDefault(); }}
      onDrop={e => {
        if (!e.dataTransfer.files.length) return;
        e.preventDefault(); e.stopPropagation(); void addFiles([...e.dataTransfer.files]);
      }}>
      <input ref={fileInput} type="file" hidden onChange={e => void addFiles([...(e.target.files ?? [])], versionTarget.current)} />
      <div className="series-library-types" role="group" aria-label="资产分类">
        {types.map(type => {
          const Icon = kindIcons[type];
          const count = allAssets.filter(asset => asset.kind === type).length + (type === "image" ? allCharacters.length : 0);
          return <button type="button" key={type} aria-pressed={kind === type}
            onClick={() => { setKind(type); setCategory("all"); setViewing(undefined); setPickError(""); }}>
            <Icon size={17} aria-hidden="true" />{kinds[type]}
            {visible.data && <span className="lc-number" aria-hidden="true">{count}</span>}
          </button>;
        })}
      </div>
      <div className="series-library-content">
      <div className="series-library-categories" role="group" aria-label="资产范围">
        {([["series", "全作品"], ["season", "本季"], ["episode", "本集"], ["favorites", "收藏"], ["shared", "本机公共"]] as const).map(([key, label]) =>
          <button key={key} type="button" aria-pressed={scope === key}
            disabled={pending} onClick={() => { setNotice(""); setPickError(""); transfer.reset(); setScope(key); setCategory("all"); setViewing(undefined); }}>{label}</button>)}
      </div>
      <div className="series-library-toolbar">
        {canvas && !pick && !dock && <Button type="button" variant="ghost" onClick={() => setDocked(true)}>
          <PanelLeft size={16} />拖到画布</Button>}
        <label className="series-library-search"><Search size={16} />
          <input type="search" aria-label="搜索资产" placeholder="搜索名称或集号"
            value={search} onChange={event => { setSearch(event.target.value); setViewing(undefined); }} />
        </label>
        {!shared && types.some(type => type !== "document") && <>
          <Button type="button" variant="ghost" disabled={pending} onClick={() => chooseFiles()} title="图片、MP4 或 WAV">
            <Upload size={16} />导入文件
          </Button>
          <Button type="button" variant="ghost" disabled={pending} onClick={() => void pasteFromClipboard()}>
            <ClipboardPaste size={16} />粘贴
          </Button>
        </>}
        {!shared && !pick && kind === "image" && <Button type="button" onClick={() => { save.reset(); setImporting(value => !value); }}
          disabled={pending} aria-expanded={importing}><ImagePlus size={16} />{importing ? "收起导入" : "导入定妆"}</Button>}
      </div>
      {categories.length > 2 && <div className="series-library-categories" role="group" aria-label="按产物类型筛选">
        {categories.map(value => <button type="button" key={value} aria-pressed={currentCategory === value}
          onClick={() => { setCategory(value); setViewing(undefined); setPickError(""); }}>
          {categoryLabels[value] ?? value}
        </button>)}
      </div>}
      {!shared && kind === "image" && importing && <form className="series-library-form" onSubmit={importAsset}>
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
          <Button type="button" disabled={!documentText || document.isError} onClick={async () => {
            try { await navigator.clipboard.writeText(documentText); setNotice("文档正文已复制"); }
            catch { setNotice("复制失败，请检查系统剪贴板权限。"); }
          }}><Copy size={14} />复制正文</Button>
          <a className="button button--ghost" download={`${viewing.title}.json`} href={documentUrl}><Download size={14} />下载</a>
        </div>
        <strong>{viewing.title}</strong>
        {document.isPending ? <p role="status">正在读取…</p> : document.error ? <p role="alert">{document.error.message}</p>
          : <pre>{documentText}</pre>}
      </section> : visible.isPending ? <p role="status">正在读取资产库…</p> : visible.error ? <div>
        <p className="form-error" role="alert">{visible.error.message}</p>
        <Button type="button" onClick={() => void visible.refetch()}>重试</Button>
      </div> : !assets.length && !characters.length ? <p className="series-library-empty">
        <KindIcon aria-hidden="true" size={36} strokeWidth={1.25} />
        {term ? "未找到匹配的资产" : shared ? "暂无共享素材" : scope === "favorites" ? "暂无收藏" : scope === "season" ? "本季暂无此类素材" : scope === "episode" ? "本集暂无此类素材" : "本作品暂无" + kinds[kind]}
        {term && <Button type="button" variant="ghost" onClick={() => setSearch("")}>清空搜索</Button>}
      </p> : <ul className="series-library-grid">
        {characters.map(asset => {
          const title = `${asset.sheet.name} · ${asset.label}`;
          const chosen = pick?.selection?.includes(asset.id) ?? false;
          return <li className="series-library-card" key={asset.id} {...dragProps(asset)}>
            <button type="button" className="series-library-image" aria-label={`预览${title}`}
              onClick={() => setPreview({ kind: "character", asset })}>
              <img src={asset.image} alt={title} loading="lazy" />
            </button>
            <div className="series-library-card-details">
              <div className="series-library-card-heading">{dock && <GripVertical size={15} />}<strong title={title}>{title}</strong>{asset.preferred && <small>默认定妆</small>}</div>
              <p>{asset.episode} · 角色参考图</p>
              {assetTools(asset)}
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
                    <Button type="button" variant="ghost" className="series-asset-icon" aria-label={`复制${title}`} title="复制图片"
                      onClick={() => void copyItem(asset)}><Copy size={15} /></Button>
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
          return <li className="series-library-card" key={asset.id} {...dragProps(asset)}>
            <div className="series-asset-preview">
              {asset.kind === "image" ? <button type="button" className="series-library-image" aria-label={`预览${asset.title}`}
                onClick={() => setPreview({ kind: "asset", asset })}><img src={url} alt={asset.title} loading="lazy" /></button>
                : asset.kind === "video" ? <MediaPreview media={{ image: asset.poster, video: url, alt: asset.title }} />
                : asset.kind === "audio" ? <div className="series-asset-placeholder"><AudioLines size={26} />
                  <audio src={url} controls preload="none" aria-label={asset.title} /></div>
                : <div className="series-asset-placeholder"><FileText size={28} />{asset.format === "blend" && <small>.blend</small>}</div>}
            </div>
            <div className="series-library-card-details">
              <div className="series-library-card-heading">{dock && <GripVertical size={15} />}<strong title={asset.title}>{asset.title}</strong></div>
              <p>{asset.episode} · {asset.type === "previs.preview" ? "白模预演" : asset.format === "blend" ? "Blender 工程" : asset.type.startsWith("canvas.") ? kinds[asset.kind] : dependencyLabel(asset.type)}</p>
              {asset.clip && <p>动作片段 · {asset.clip.start.toFixed(2)} – {asset.clip.end.toFixed(2)} 秒</p>}
              {assetTools(asset)}
              <div className="series-library-card-actions">
                {!shared && !pick && asset.kind === "video" &&
                  <Button type="button" variant="ghost" onClick={() => setClip(asset)}><Scissors size={15} />截取动作</Button>}
                {pick ? <>
                  {asset.kind === "image" && pick.adoptType && (pick.adoptType === asset.type || asset.type === "canvas.image") && pick.onAdopt &&
                    <Button type="button" onClick={() => setPickError(pick.onAdopt!(asset) || "")}>直接复用</Button>}
                  <Button type="button" onClick={() => pickAsset(asset)}>添加{kinds[kind]}</Button>
                </> : <>
                  <Button type="button" variant="ghost" className="series-asset-icon" aria-label={`复制${asset.title}`}
                    title={asset.kind === "image" ? "复制图片" : "复制链接"} onClick={() => void copyItem(asset)}><Copy size={15} /></Button>
                  {!shared && <Button type="button" variant="ghost" className="series-asset-icon" aria-label={`重命名${asset.title}`}
                    title="重命名" onClick={() => openRename(asset)}><Pencil size={15} /></Button>}
                  {mediaLink(url) ? <a className="button button--ghost series-asset-icon" href={mediaLink(url)} download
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
    </div>
    {clip && <ClipAsset asset={clip} seriesKey={series.key} episode={episode} close={() => setClip(undefined)}
      done={duplicate => { setClip(undefined); setSearch(""); setCategory("all"); setScope("series");
        setNotice(duplicate ? "已收录相同片段" : "已另存动作片段"); void invalidate(); }} />}
    {detail && <Modal open onOpenChange={open => { if (!open) setDetail(undefined); }}
      title="版本与引用" description={itemTitle(detail)} className="series-version-dialog">
      <div className="series-versions">
        {versions.map(item => {
          const url = itemUrl(item);
          const refs = catalog.uses.get(item.id) ?? [];
          return <section key={item.id}>
            {!("kind" in item) || item.kind === "image" ? <img src={url} alt={itemTitle(item)} />
              : item.kind === "video" ? <video controls preload="metadata" src={url} />
              : item.kind === "audio" ? <audio controls preload="metadata" src={url} /> : null}
            <strong>v{revisionOf(item)} · {itemTitle(item)}</strong>
            <span>{item.episode}{"kind" in item && item.sceneVersion ? " · 场景结构 v" + item.sceneVersion : ""}
              {"kind" in item && item.variant ? " · " + item.variant : ""}</span>
            {refs.map(link => <small key={link.episode + link.id}>{link.episode} · {link.title}</small>)}
            {!refs.length && <small>本机画布未找到引用</small>}
            {"kind" in item && pick?.adoptType && (pick.adoptType === item.type || item.type === "canvas.image") && pick.onAdopt &&
              <Button type="button" onClick={() => { setDetail(undefined); setPickError(pick.onAdopt!(item) || ""); }}>采用此版</Button>}
            {!("kind" in item) && pick?.onCharacter &&
              <Button type="button" onClick={() => { setDetail(undefined); pick.onCharacter!(item, "reuse"); }}>采用此版</Button>}
          </section>;
        })}
      </div>
      {"kind" in detail && detail.kind !== "document" && !pick && <div className="form-actions">
        <Button type="button" disabled={pending} onClick={() => { setDetail(undefined); chooseFiles(detail); }}>
          <Upload size={15} />新增版本
        </Button>
      </div>}
    </Modal>}
    {sharing && <Modal open onOpenChange={open => { if (!open && !transfer.isPending) setSharing(undefined); }}
      title="共享到本机公共库？" description={`本机其他项目将可使用「` + itemTitle(sharing) + "」的文件和名称。不会共享提示词或项目绑定。"}>
      {transfer.error && <p className="form-error" role="alert">{transfer.error.message}</p>}
      <div className="form-actions">
        <Button type="button" variant="ghost" disabled={pending} onClick={() => setSharing(undefined)}>取消</Button>
        <Button type="button" variant="primary" disabled={pending}
          onClick={() => transfer.mutate({ id: sharing.id, take: false })}>确认共享</Button>
      </div>
    </Modal>}
    {deleting && <Modal open onOpenChange={open => { if (!open && !remove.isPending) setDeleting(undefined); }}
      title={shared ? "从本机公共库移除？" : "删除资产？"} description={`从库中移除「${deleting.title}」。画布上已有的产物和引用仍然可用。`}>
      <div className="run-form">
        {remove.error && <p className="form-error" role="alert">{remove.error.message}</p>}
        <div className="form-actions">
          <Button type="button" variant="ghost" disabled={remove.isPending} onClick={() => setDeleting(undefined)}>取消</Button>
          <Button type="button" variant="primary" disabled={remove.isPending}
            onClick={() => remove.mutate(deleting.id)}>{remove.isPending ? "正在删除…" : "确认删除"}</Button>
        </div>
      </div>
    </Modal>}
    {preview && <Modal open onOpenChange={open => { if (!open) setPreview(undefined); }}
      title={preview.kind === "character" ? `${preview.asset.sheet.name} · ${preview.asset.label}` : preview.asset.title}
      description={preview.kind === "character" ? preview.asset.episode : preview.asset.type.startsWith("canvas.") ? kinds[preview.asset.kind] : dependencyLabel(preview.asset.type)}>
      <div className="series-asset-preview-dialog">
        <div className="series-asset-preview-media">
          <img src={preview.kind === "character" ? preview.asset.image : preview.asset.url} alt={
            preview.kind === "character" ? preview.asset.sheet.name : preview.asset.title} />
        </div>
        <div className="form-actions">
          <Button type="button" onClick={() => void copyItem(preview.asset)}><Copy size={15} />复制图片</Button>
          {!shared && preview.kind === "asset" && <Button type="button" variant="ghost" onClick={() => {
            setPreview(undefined);
            openRename(preview.asset);
          }}><Pencil size={15} />重命名</Button>}
          <Button type="button" variant="ghost" onClick={() => setPreview(undefined)}><X size={15} />关闭</Button>
        </div>
      </div>
    </Modal>}
    {renameTarget && <Modal open onOpenChange={open => { if (!open && !rename.isPending) setRenameTarget(undefined); }}
      title="重命名资产" description="只修改资产库里的显示名称，不改变文件或引用。">
      <form className="run-form" onSubmit={event => {
        event.preventDefault();
        const title = renameValue.trim();
        if (title) rename.mutate({ id: renameTarget.id, title });
      }}>
        <label>名称<input autoFocus value={renameValue} maxLength={240} disabled={rename.isPending}
          onChange={event => setRenameValue(event.target.value)} /></label>
        {rename.error && <p className="form-error" role="alert">{rename.error.message}</p>}
        <div className="form-actions">
          <Button type="button" variant="ghost" disabled={rename.isPending} onClick={() => setRenameTarget(undefined)}>取消</Button>
          <Button type="submit" variant="primary" disabled={rename.isPending || !renameValue.trim()}>
            {rename.isPending ? "保存中…" : "保存"}
          </Button>
        </div>
      </form>
    </Modal>}
  </>;
  if (dock) return createPortal(<aside className="series-library-dock" aria-label="拖放资产" onKeyDown={event => {
    if (event.key === "Escape" && !pending && !event.defaultPrevented && event.currentTarget.contains(event.target as Node)) onClose();
  }}>
    <header><strong>资产库</strong><small>拖到节点或画布空白处</small>
      <Button type="button" variant="ghost" aria-label="展开资产库" onClick={() => setDocked(false)}><Expand size={15} /></Button>
      <Button type="button" variant="ghost" aria-label="关闭资产库" disabled={pending} onClick={onClose}><X size={17} /></Button>
    </header>
    {body}
  </aside>, window.document.body);
  return <Modal open onOpenChange={open => { if (!open && !pending) onClose(); }}
    title={pick ? "从资产库添加" : "资产库"} description={series.title} className="series-library-dialog">
    {body}
  </Modal>;
}
