import { useEffect, useRef, useState } from "react";
import { DocumentStudy, DocumentOriginal, type Library, type SourceRef, type Point } from "./DocumentStudy";
import { SemanticSettings } from "./SemanticSettings";
import { StoryGraph } from "./StoryGraph";
import { BookOpen, Plus, Trash2 } from "lucide-react";
import { Button, Modal } from "../../shared/ui/primitives";
import { readJson, type CanvasModelChoice, type SeriesProfile } from "../../shared/api/client";
import type { EngineNode, EnginePlanRequest } from "./enginePlan";
import type { SeriesContext } from "./SeriesAssetLibrary";
import { analyzeSeason, passages, storyRequest, storySource, type Impact, type StoryBook, type StoryDetails,
  type StoryEvent, type StorySource, type WorkFacts } from "./storyBook";
import "./storyBook.css";

const tabs = ["作品", "资料", "分集", "图谱", "连续性", "视听", "影响"] as const;
const labels = { theme: "故事主线", world: "世界规则", cast: "固定人物设定", ending: "结局 · 仅全作品视角可见",
  visual: "画风、材质与镜头基调", sound: "声音、表演与配乐基调", goal: "本集目标", turn: "关键转折",
  relations: "人物关系变化", endingState: "已核实的收场状态" };
const kinds = ["知情","关系","持物","造型","地点","伏笔","状态"];
const errorText = (e: unknown) => e instanceof Error ? e.message : "载入失败，请重试。";

type Passage = {id:string; title:string; excerpt:string; location:string;documentId?:string;line?:number};

export function StoryBookPanel({ series, board, request, nodes, close, updated, locate }: {
  series: SeriesContext; board: string; request?: EnginePlanRequest; nodes: EngineNode[];
  close: () => void; updated: (impact: Impact[], revision:number) => void; locate: (id: string, rerun: boolean) => void;
}) {
  const [tab, setTab] = useState<typeof tabs[number]>("作品");
  const [version, setVersion] = useState(0);
  const [book, setBook] = useState<StoryBook>();
  const [profiles, setProfiles] = useState<SeriesProfile[]>([]);
  const [library, setLibrary] = useState<Library>();
  const [query, setQuery] = useState("");
  const [sourceRef,openSource]=useState<SourceRef>();
  const [points,setPoints]=useState<Point[]>([]);
  const [readVersion,setReadVersion]=useState("");
  const [progress,setProgress]=useState("");
  const [chosenDocs, setChosenDocs] = useState<string[]>([]);
  const [found, setFound] = useState<Passage[]>([]);
  const [active, setActive] = useState(board);
  const [whole, setWhole] = useState(false);
  const [saved, setSaved] = useState(false);
  const [sources, setSources] = useState<StorySource[]>([]);
  const [impact, setImpact] = useState<Impact[]>([]);
  const [warnings, setWarnings] = useState<string[]>([]);
  const [edited, setEdited] = useState<string[]>([]);
  const [busy, setBusy] = useState("读取本季剧本");
  const [notice, setNotice] = useState("");
  const [models, setModels] = useState<CanvasModelChoice[]>([]);
  const [model, setModel] = useState("");
  const [ask, setAsk] = useState(false);
  const task = useRef<AbortController | null>(null);
  const season = series.season?.id ?? "S01";
  const key = series.key;
  const [initial] = useState({ series, request });
  useEffect(() => {
    const controller = new AbortController();
    const signal = controller.signal;
    void readJson<{models: CanvasModelChoice[]}>("/v1/director/models", { signal }).then(
      data => setModels(data.models)).catch(() => {});
    async function load() {
      const rows = initial.series.episodes.filter(item => whole || (item.seasonId ?? "S01") === season)
        .map(item => storySource(item, item.id === board ? initial.request : undefined));
      setSources(rows);
      const base = await storyRequest(key,"read",{},signal);
      const view = await storyRequest(key,"preview",{version:base.book.version,sources:rows,style:initial.series.style},signal);
      if (signal.aborted) return;
      setProfiles(base.profiles ?? []); setBook(view.book); setVersion(base.book.version);
      setImpact(view.impact ?? []); setWarnings(view.warnings ?? []);
      if (view.book.version !== base.book.version) setNotice("本季原文已建立索引。保存后，后续岗位将按生效集读取。");
    }
    void load().catch(e => { if (!signal.aborted) setNotice(errorText(e)); }).finally(() => { if (!signal.aborted) setBusy(""); });
    return () => { controller.abort(); task.current?.abort(); };
  }, [board, initial, key, season, whole]);
  useEffect(() => {
    if (tab !== "资料") return;
    const abort = new AbortController();
    void storyRequest<Library>(key,"library",{},abort.signal).then(setLibrary)
      .catch(error=>{if (!abort.signal.aborted) setNotice(errorText(error));});
    return () => abort.abort();
  }, [key,tab]);
  const selectedDocs = library?.documents.filter(d=>(!chosenDocs.length || chosenDocs.includes(d.id)) && d.scope==="work" && d.length) ?? [];
  function refreshLibrary(next:Library){
    setLibrary(next);setFound([]);setPoints([]);setProgress("");updated([],version);
  }
  async function acceptEvidence(){
    if (!library || library.revision!==readVersion || !points.length || busy) return;
    setBusy("保存交接依据");
    try {
      refreshLibrary(await storyRequest<Library>(key,"study-accept",{
        revision:readVersion,confirmed:true,evidence:points,
      }));
      setNotice("已保存交接依据。作品设定草案需单独保存。");
    } catch(e){setNotice(errorText(e));} finally {setBusy("");}
  }
  async function digestDocs() {
    if (!library || !book || !model || busy || !selectedDocs.length) return;
    const controller = new AbortController();
    task.current=controller; setNotice("");setBusy("核对阅读范围");
    try {
      const revision=library.revision;
      const limits=await storyRequest<{partSize:number;summaryLimit:number}>(key,"study-plan",{revision,model},controller.signal);
      const total=selectedDocs.reduce((n,d)=>n+d.length,0);
      const requests=1+selectedDocs.reduce((n,d)=>n+Math.ceil(d.length/limits.partSize),0);
      if (requests>41) throw new Error("本批需要超过 40 个阅读段，请减少所选文档。");
      if (!window.confirm(`将 ${selectedDocs.length} 份资料的 ${total.toLocaleString()} 字分段交给 ${model}，最多 ${requests} 次文本调用，按供应商计费。结果供核对，不会启动制作。继续吗？`)) return;
      let read=0,rejected=0;
      const summaries=[];
      const evidence:Point[]=[];
      setPoints([]);setReadVersion(revision);setProgress("");
      for (const doc of selectedDocs) {
        for(let offset=0;offset<doc.length;) {
          if(controller.signal.aborted || summaries.length>=requests-1) throw new Error("阅读范围已变化，请重新核对。");
          setBusy(`通读 ${doc.name} · 第 ${summaries.length+1}/${requests-1} 段`);
          const result=await storyRequest<{summary:string;evidence:Point[];nextOffset:number;rejected:number}>(key,"study-part",{
            id:doc.id,offset,revision,model,confirmModelUse:true},controller.signal);
          if (!result.summary || result.nextOffset<=offset || result.nextOffset>doc.length) throw new Error("本段未能完整读取。");
          summaries.push({name:doc.name,offset,summary:result.summary});
          evidence.push(...result.evidence);rejected+=result.rejected;
          read+=result.nextOffset-offset;offset=result.nextOffset;
          setProgress(`模型已读 ${read.toLocaleString()} / ${total.toLocaleString()} 字，已核对 ${evidence.length} 条原文`+
            (rejected?`，另有 ${rejected} 条无法定位，未采用`:""));
        }
      }
      setPoints(evidence);
      const source=JSON.stringify(summaries);
      if (source.length>limits.summaryLimit) throw new Error("已读完原文，但摘要超出模型窗口。可先核对原文依据，再分批汇总。");
      setBusy("整理作品级设定");
      const result=await storyRequest<{globalInfo:WorkFacts}>(key,"analyze",{
        unit:"reference-summary",source,model,confirmModelUse:true,revision},controller.signal);
      const info={...book.globalInfo};
      for (const field of Object.keys(info) as (keyof WorkFacts)[])
        if (!info[field]) info[field]=result.globalInfo[field]??"";
      change({globalInfo:info});
      setNotice("已将摘要填入「作品」和「视听」空白项。核对后保存交接。");
    } catch(e){setNotice(controller.signal.aborted?"后续阅读已停止，已提交的调用仍可能计费。":errorText(e));}
    finally {task.current=null;setBusy("");}
  }
  async function lookup() {
    if (!query.trim()) return;
    setBusy("检索中"); setFound([]);
    try {
      const data = await storyRequest<{sources:Passage[];methods:string[];warning:string}>(key,"search",{query:query.trim()});
      setFound(data.sources); setNotice([data.methods?.join(" · "),data.warning,data.sources.length ? "" : "没有匹配内容。"].filter(Boolean).join("　"));
    } catch (error) { setNotice(errorText(error)); } finally { setBusy(""); }
  }
  async function forget(id:string,name:string) {
    if (!library || !window.confirm(`从作品资料库移除「${name}」？原文件与现有产物会保留。`)) return;
    setBusy("移除资料");
    try {
      refreshLibrary(await storyRequest<Library>(key,"forget",{id,confirmed:true,revision:library.revision}));
      setFound([]);setChosenDocs(docs=>docs.filter(key=>key!==id));setNotice("资料已移除。");
    } catch (error) { setNotice(errorText(error)); } finally { setBusy(""); }
  }
  const episode = book?.episodes.find(e => e.id === active);
  const parts = passages(sources);
  const canAnalyze = sources.length <= 60 && parts.length <= 40;
  const affected = impact.find(row => row.id === board)?.products ?? [];
  const visibleNodes = nodes.filter(n => affected.includes(n.artifact) && !n.freeCreation && n.source === undefined);
  function change(value: Partial<StoryBook>) {
    setBook(old => old && { ...old, ...value }); setNotice(""); setImpact([]); setSaved(false);
  }
  function detail(field: keyof StoryDetails, value: string) {
    if (!book || !episode) return;
    setEdited(prev => [...new Set([...prev,active])]);
    change({episodes:book.episodes.map(e => e.id === active ? {...e,detail:{...e.detail,[field]:value}} : e)});
  }
  function updateEvent(i: number, value: Partial<StoryEvent>) {
    change({events:book!.events.map((row,j) => j === i ? {...row,...value} : row)});
  }
  async function save(action: "save" | "preview") {
    if (!book || busy) return;
    setBusy(action === "save" ? "保存中" : "正在计算影响");
    setSaved(false);
    try {
      const live = initial.series.episodes.filter(item => whole || (item.seasonId ?? "S01") === season)
        .map(item => storySource(item));
      if (live.some((item,i) => item.id !== board && item.script !== sources[i]?.script))
        throw new Error("其他分集已修改，请关闭后重新载入。");
      const {globalInfo,seasons,events,graph,styleId,voiceIds} = book;
      const details = Object.fromEntries(book.episodes.filter(e => edited.includes(e.id)).map(e => [e.id,e.detail]));
      const data = await storyRequest(key,action,{version, sources, patch:{globalInfo,seasons,details,events,graph,styleId,voiceIds}});
      setImpact(data.impact ?? []); setWarnings(data.warnings ?? []); setTab("影响");
      if (action === "save") {
        setVersion(data.book.version); setBook(data.book); setEdited([]);
        setSaved(true); updated(data.impact ?? [], data.book.version);
        setNotice("已保存。原产物保留，未启动生成。");
      } else { setSaved(false); setNotice("以下为预计影响，尚未保存。"); }
    } catch (e) { setNotice(errorText(e)); } finally { setBusy(""); }
  }
  async function analyze() {
    if (!model || !book || busy) return;
    const controller = new AbortController();
    task.current = controller; setAsk(false); setNotice("");
    try {
      const draft = await analyzeSeason(key,model,sources,controller.signal,setBusy);
      const ids = new Map(sources.map(item => [item.code,item.id]));
      if (ids.size !== sources.length) throw new Error("不同季出现相同集号，请按季分析。");
      const details = new Map(draft.episodes.map(e => [ids.get(e.code), e]));
      if (details.has(undefined) || details.size !== draft.episodes.length)
        throw new Error("模型给出的集号重复或不存在，未修改原资料。");
      if (sources.some(e => e.script.trim() && !details.has(e.id))) throw new Error("模型返回的分集不完整，未替换现有资料。");
      const globalInfo = {...book.globalInfo};
      for (const field of Object.keys(globalInfo) as (keyof WorkFacts)[])
        if (!globalInfo[field]) globalInfo[field] = draft.globalInfo[field] ?? "";
      const proposals = draft.events.map(e => {
        const start = ids.get(e.start), end = ids.get(e.end);
        if (!start || e.end && !end || !kinds.includes(e.kind) || typeof e.fact !== "string")
          throw new Error("模型给出的连续性事项缺少有效集号或类型，未替换原资料。");
        return {kind:e.kind,actor:String(e.actor ?? ""),fact:e.fact,start,end:end ?? "",payoff:String(e.payoff ?? "")};
      });
      const added = proposals.filter(e => !book.events.some(old => old.start === e.start && old.fact === e.fact));
      const episodes = book.episodes.map(e => {
        const proposed = details.get(e.id);
        if (!proposed || e.approved || edited.includes(e.id)) return e;
        return {...e, detail: { ...e.detail, goal:String(proposed.goal || e.detail.goal),
          turn:String(proposed.turn ?? ""), relations:String(proposed.relations ?? "") }};
      });
      setEdited([...new Set([...edited, ...episodes.filter(e => !e.approved && details.has(e.id)).map(e => e.id)])]);
      const graph=[...book.graph??[]];
      const mapped=new Map<string,string>();
      for (const e of draft.graph??[]) {
        const old=graph.find(g=>g.start===ids.get(e.start) && g.end===(ids.get(e.end)??"") &&
          g.mode===e.mode && g.holder===e.holder && g.subject===e.subject && g.relation===e.relation && g.object===e.object);
        mapped.set(e.id,old?.id??crypto.randomUUID());
      }
      for (const e of draft.graph??[]) {
        const id=mapped.get(e.id)!;
        if (!graph.some(g=>g.id===id)) graph.push({...e,id,start:ids.get(e.start)!,end:ids.get(e.end)??"",
          causes:e.causes.map(c=>mapped.get(c)!)});
      }
      change({globalInfo, episodes, graph, seasons:whole ? book.seasons : {...book.seasons,[season]:book.seasons[season] || draft.seasonGoal},
        events:[...book.events,...added]});
      setNotice("模型草案已填入空白项。请核对各集、知识边界和伏笔，再保存。"); setTab("作品");
    } catch (e) { setNotice(controller.signal.aborted ? "已停止后续分析。已提交的请求仍可能计费。" : errorText(e)); }
    finally { setBusy(""); task.current=null; }
  }
  const fields = (names: (keyof WorkFacts)[]) => names.map(field => <label key={field}>{labels[field]}
    <textarea rows={field === "cast" ? 4 : 2} value={book!.globalInfo[field]} onChange={e =>
      change({globalInfo:{...book!.globalInfo,[field]:e.target.value}})} /></label>);
  const options = book?.episodes.map(e => <option key={e.id} value={e.id}>{e.season} · {e.code} {e.title}</option>);
  return <Modal open title="作品圣经" className="story-modal" onOpenChange={open => { if (!open && !busy) close(); }}>
    <div className="story-panel">
      <header><BookOpen size={16}/><strong>{series.title}</strong><span>{whole ? "全作品" : series.season?.title} · {sources.length} 集 · 版本 {version}</span></header>
      <nav>{tabs.map(item => <button type="button" key={item} aria-pressed={item===tab} onClick={() => setTab(item)}>{item}</button>)}</nav>
      {book && <fieldset disabled={!!busy}>
        {tab==="图谱" && <StoryGraph book={book} active={active} select={setActive} change={graph=>change({graph})}/>}
        {tab==="作品" && <>
          {initial.series.episodes.some(e => (e.seasonId ?? "S01") !== season) && <label>阅读范围<select value={whole ? "work" : "season"} onChange={e=>{ if (!window.confirm("切换阅读范围会重新加载已保存的交接。继续吗？")) return; setBusy("读取原文"); setBook(undefined); setActive(board); setEdited([]); setNotice(""); setAsk(false); setSaved(false); setWhole(e.target.value==="work"); }}><option value="season">本季</option><option value="work">全作品</option></select></label>}
          <div className="story-row">
            <select aria-label="分析模型" value={model} onChange={e => {setModel(e.target.value);setAsk(false);}}>
              <option value="">选择分析模型</option>{models.map(m => <option key={m.id} value={m.id}>{m.title}</option>)}
            </select>
            <Button variant="secondary" type="button" disabled={!model || !parts.length || !canAnalyze} onClick={() => setAsk(true)}>{whole ? "通读全作" : "通读本季"}</Button>
          </div>
          {!canAnalyze && <p>单次分析支持 60 集、40 个阅读段，请按季处理。</p>}
          {ask && <div className="story-review">将{whole ? "全作品" : "本季"}原文分成 {parts.length} 段发送给所选模型，再汇总一次。最多 {parts.length+1} 次文本调用，按供应商计费。
            <div className="story-row"><Button type="button" onClick={() => void analyze()}>确认分析</Button>
            <Button type="button" variant="ghost" onClick={() => setAsk(false)}>取消</Button></div></div>}
          {fields(["theme","world","cast","ending"])}
          <label>本季主线<textarea rows={3} value={book.seasons[season] ?? ""} onChange={e => change({seasons:{...book.seasons,[season]:e.target.value}})} /></label>
        </>}
        {tab==="资料" && <>
          <div className="story-row">
            <input type="search" value={query} maxLength={300} aria-label="搜索作品资料" placeholder="搜索人物、地点、台词或设定"
              onKeyDown={e=>{if (e.key==="Enter" && !e.nativeEvent.isComposing) {e.preventDefault(); void lookup();}}}
              onChange={e=>setQuery(e.target.value)}/>
            <Button type="button" variant="secondary" disabled={!query.trim()} onClick={()=>void lookup()}>检索</Button>
          </div>
          <SemanticSettings seriesKey={key}/>
          {library?.documents.some(d=>d.length) && <DocumentStudy seriesKey={key} library={library} board={board}
            episode={sources.find(d=>d.id===board)?.code??"本集"} season={season}
            script={sources.find(d=>d.id===board)?.script??""} onChange={refreshLibrary} open={openSource}/>}
          {sourceRef && library && <DocumentOriginal seriesKey={key} board={board} revision={library.revision} season={season}
            source={sourceRef} close={()=>openSource(undefined)}/>}
          {progress && <p role="status">{progress}</p>}
          {points.length>0 && library?.revision===readVersion && <details className="document-study" open>
            <summary>核对模型提取的原文 · {points.length}</summary>
            {points.map((p,i)=><article key={i}>
              <strong>{p.label}</strong>　{p.quote}
              <div className="study-option">
                <button type="button" className="study-source" onClick={()=>openSource(p)}>{p.title} · 第{p.line}行</button>
                <button type="button" onClick={()=>setPoints(old=>old.filter((_,n)=>i!==n))}>排除</button>
              </div></article>)}
            <button type="button" onClick={()=>void acceptEvidence()}>确认交接这 {points.length} 条原文</button>
          </details>}
          {!!library?.documents.some(d=>d.scope==="work" && d.length) && <>
            <div className="story-row">
              <select aria-label="资料提炼模型" value={model} onChange={e=>setModel(e.target.value)}>
                <option value="">选择分析模型</option>{models.map(m=><option key={m.id} value={m.id}>{m.title}</option>)}
              </select>
              <Button type="button" variant="secondary" disabled={!model || !selectedDocs.length}
                onClick={()=>void digestDocs()}>{chosenDocs.length?"通读已选":"通读全部作品资料"} · {selectedDocs.length}</Button>
            </div>
            {!!chosenDocs.length && <button type="button" onClick={()=>setChosenDocs([])}>清空选择</button>}
          </>}
          {found.map(row=><div className="story-review" key={row.id}>
            <strong>【{row.id}】{row.title}</strong><p>{row.location}</p><p>{row.excerpt}</p>
            {row.documentId && row.line && <button type="button" onClick={()=>openSource({documentId:row.documentId!,line:row.line!})}>回查原文</button>}</div>)}
          {library && !library.documents.length && <p>在小导中上传资料并发送「吸收」，核对分类后确认保存。上一次的文件可从小导更多操作中找回。</p>}
          {library?.documents.map(doc=><div className="story-event story-row" key={doc.id}>
            <span><strong>{doc.name}</strong><br/>{doc.label} · {doc.scope==="work" ? "作品" : doc.scope==="season" ? "季" : "单集"} · v{doc.revision}
              {doc.length ? ` · ${doc.length.toLocaleString()} 字` : " · 素材引用"}</span>
            {!!doc.length && <button type="button" onClick={()=>openSource({documentId:doc.id,line:1})}>原文</button>}
            {!!doc.length && doc.scope==="work" && <Button type="button" variant="secondary" aria-pressed={chosenDocs.includes(doc.id)}
              onClick={()=>setChosenDocs(old=>old.includes(doc.id)?old.filter(id=>id!==doc.id):[...old,doc.id])}>
              {chosenDocs.includes(doc.id)?"已选":"选择"}</Button>}
            <button type="button" aria-label={"移除 "+doc.name} onClick={()=>void forget(doc.id,doc.name)}><Trash2 size={15}/></button>
          </div>)}
        </>}
        {tab==="分集" && episode && <>
          <label>查看分集<select value={active} onChange={e => setActive(e.target.value)}>{options}</select></label>
          <p>{episode.index.length} 字 · {episode.index.scenes} 场 · {episode.index.segments.length} 段</p>
          <p>{episode.index.cast.join("、")} {episode.index.places.join("、")}</p>
          <details><summary>原文索引</summary>{episode.index.segments.map(part =>
            <p key={part.start}>{part.start+1}–{part.end}　{part.excerpt}</p>)}</details>
          {episode.previous && <div className="story-review">原文有变化，上一版交接已暂停。<p>{Object.values(episode.previous).join(" ")}</p></div>}
          {(["goal","turn","relations","endingState"] as const).map(k => <label key={k}>{labels[k]}
            <textarea rows={2} value={episode.detail[k]} onChange={e => detail(k,e.target.value)}/></label>)}
          {book.proposals[active] && <div className="story-review">分镜拟定收场 · 未核实
            <p>{book.proposals[active].end} {book.proposals[active].holdings} {book.proposals[active].light}</p>
            <Button type="button" onClick={() => detail("endingState",book.proposals[active].end)}>我已核对画面，采用收场</Button>
          </div>}
        </>}
        {tab==="连续性" && <>
          <p>按生效集开始传递，结束集留空则持续有效。揭晓内容只在结束集交给编剧。</p>
          {book.events.map((item,i) => <div className="story-event" key={i}>
            {item.pending && <div className="story-review">原文已变，当前暂停传递。<Button type="button" onClick={()=>updateEvent(i,{pending:false})}>已核对，恢复传递</Button></div>}
            <div className="story-row">
              <select aria-label="事项类型" value={item.kind} onChange={e=>updateEvent(i,{kind:e.target.value})}>
                {kinds.map(k=><option key={k}>{k}</option>)}</select>
              <input aria-label="相关人物" placeholder="相关人物" value={item.actor} onChange={e=>updateEvent(i,{actor:e.target.value})}/>
              <button type="button" aria-label="移除事项" onClick={()=>change({events:book.events.filter((_,j)=>i!==j)})}><Trash2 size={16}/></button>
            </div>
            <div className="story-row">
              <label>生效集<select value={item.start} onChange={e=>updateEvent(i,{start:e.target.value})}>{options}</select></label>
              <label>结束集<select value={item.end} onChange={e=>updateEvent(i,{end:e.target.value})}><option value="">持续有效</option>{options}</select></label>
            </div>
            <input aria-label="生效事实" value={item.fact} placeholder="本集起可见的事实" onChange={e=>updateEvent(i,{fact:e.target.value})}/>
            {item.kind==="伏笔" && <input aria-label="揭晓内容" value={item.payoff} placeholder="只在揭晓集出现的真相" onChange={e=>updateEvent(i,{payoff:e.target.value})}/>}
          </div>)}
          <Button type="button" variant="secondary" onClick={()=>change({events:[...book.events,
            {kind:"知情",actor:"",fact:"",start:active,end:"",payoff:""}]})}><Plus size={15}/>添加事项</Button>
        </>}
        {tab==="视听" && <>
          {fields(["visual","sound"])}
          <label>默认画风版本<select value={book.styleId} onChange={e=>change({styleId:e.target.value})}>
            <option value="">沿用画布</option>{profiles.filter(p=>p.kind==="style").map(p=><option key={p.id} value={p.id}>{p.name} · v{p.revision}</option>)}
          </select></label>
          <p>节点手动设置优先。声线仅在模型一致时沿用，不自动切换付费服务。</p>
          {[...new Set(profiles.filter(p=>p.kind==="voice").map(p=>p.name))].map(name=>{
            const list=profiles.filter(p=>p.kind==="voice" && p.name===name);
            const keys=list.map(p=>p.id);
            return <label key={name}>{name} · 声线<select value={book.voiceIds.find(k=>keys.includes(k)) ?? ""}
              onChange={e=>change({voiceIds:[...book.voiceIds.filter(k=>!keys.includes(k)),e.target.value].filter(Boolean)})}>
              <option value="">沿用画布</option>{list.map(p=><option key={p.id} value={p.id}>v{p.revision} · {p.values.voice} · {p.values.voiceModel || "本机"}</option>)}
            </select></label>;
          })}
        </>}
        {tab==="影响" && <>
          {warnings.length > 0 && <div className="story-review">连续性提醒{warnings.map((warning,i)=><p key={i}>{warning}</p>)}</div>}
          <p>{impact.length ? "需要核对的分集及直接影响范围" : "没有待核对的变更"}</p>
          {impact.map(e=><p key={e.id}>{e.season} · {e.code}　{e.products.length} 类产物</p>)}
          {visibleNodes.map(n=><div key={n.id} className="story-row"><span>{n.title}</span>
            <Button variant="ghost" type="button" onClick={()=>locate(n.id,false)}>定位</Button>
            <Button variant="secondary" type="button" disabled={!saved} onClick={()=>locate(n.id,true)}>重跑此项</Button>
          </div>)}
          <details><summary>版本记录</summary>{[...book.history].reverse().map(r=><p key={r.version}>v{r.version}　{r.episodes.join("、") || "资料更新"}</p>)}</details>
        </>}
      </fieldset>}
      <footer><span role="status">{busy || notice}</span>
        {!book && !busy && whole && <Button type="button" onClick={()=>{setWhole(false); setNotice(""); setBusy("读取本季剧本");}}>返回本季</Button>}
        {task.current && <Button type="button" onClick={()=>task.current?.abort()}>停止</Button>}
        <Button type="button" variant="ghost" disabled={!!busy || !book} onClick={()=>void save("preview")}>预览影响</Button>
        <Button type="button" disabled={!!busy || !book} onClick={()=>void save("save")}>保存交接</Button>
      </footer>
    </div>
  </Modal>;
}
