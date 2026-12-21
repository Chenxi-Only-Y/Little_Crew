import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { Check, ExternalLink, Plus, Search } from "lucide-react";
import { importWebReference, searchWebReferences, type WebReferenceKind, type WebReferenceResult } from "../../shared/api/client";
import { Button, Modal } from "../../shared/ui/primitives";

import { webUrl } from "../../shared/webUrl";

export function WebReferenceSearch({ title, onClose, onUse, canAdd }: {
  title: string;
  onClose: () => void;
  onUse: (frame: string, result: WebReferenceResult) => string;
  canAdd: boolean;
}) {
  const [text, setText] = useState("");
  const [query, setQuery] = useState("");
  const [kind, setKind] = useState<WebReferenceKind>("image");
  const [added, setAdded] = useState<string[]>([]);
  const results = useQuery({
    queryKey: ["web-reference-search", kind, query], enabled: !!query, staleTime: 5 * 60_000,
    retry: false, refetchOnWindowFocus: false,
    queryFn: ({ signal }) => searchWebReferences(query, kind, signal),
  });
  const useImage = useMutation({
    mutationFn: async (result: WebReferenceResult) => {
      const { frame } = await importWebReference(result.image);
      const error = onUse(frame, result);
      if (error) throw new Error(error);
    },
    onSuccess: (_, result) => setAdded(previous => [...previous, result.image]),
  });
  const error = useImage.error || results.error;
  return <Modal open title="网页搜索" description={title} className="series-library-dialog"
    onOpenChange={open => { if (!open && !useImage.isPending) onClose(); }}>
    <div className="series-library-body">
      <form className="series-library-toolbar" onSubmit={event => {
        event.preventDefault();
        const next = text.trim();
        if (!next) return;
        useImage.reset();
        if (next === query) void results.refetch();
        else setQuery(next);
      }}>
        <div className="series-library-types" aria-label="搜索类型">
          <button type="button" aria-pressed={kind === "image"} disabled={useImage.isPending}
            onClick={() => { useImage.reset(); setKind("image"); }}>图片</button>
          <button type="button" aria-pressed={kind === "web"} disabled={useImage.isPending}
            onClick={() => { useImage.reset(); setKind("web"); }}>网页</button>
        </div>
        <label className="series-library-search">
          <Search size={17} aria-hidden="true" />
          <input value={text} aria-label="搜索关键词" placeholder="输入地点、人物、服装或物品" maxLength={240}
            onChange={event => setText(event.target.value)} />
        </label>
        <Button type="submit" variant="primary" disabled={!text.trim() || results.isFetching || useImage.isPending}>搜索</Button>
      </form>
      {error && <p className="form-error" role="alert">{error.message}</p>}
      {results.isFetching && <p className="series-library-hint" role="status">正在搜索…</p>}
      {results.data && <>
        <p className="series-library-hint">{results.data.provider === "brave" ? "Brave Search" : kind === "image" ? "Wikimedia Commons" : "维基百科"}</p>
        {results.data.results.length === 0 ? <p className="series-library-empty">没有找到相关资料，可以换一个关键词。</p> :
          <ul className={kind === "image" ? "series-library-grid" : "engine-web-reference-list"}>
            {results.data.results.map(result => {
              const address = webUrl(result.url);
              if (!address || (result.image && !webUrl(result.image))) return null;
              const used = added.includes(result.image);
              return <li className="series-library-card" key={result.image || result.url}>
                {result.image && <a className="series-library-image" href={result.url} target="_blank" rel="noreferrer" aria-label={result.title}>
                  <img src={result.image} alt="" loading="lazy" referrerPolicy="no-referrer" />
                </a>}
                <div className="series-library-card-details">
                  <a href={result.url} target="_blank" rel="noreferrer" className="engine-web-reference-source">
                    {result.title}<ExternalLink size={13} aria-hidden="true" />
                  </a>
                  <small className="series-library-hint">{address.hostname}</small>
                  {result.description && <p>{result.description}</p>}
                  {result.image && <Button type="button" disabled={used || !canAdd || useImage.isPending} onClick={() => useImage.mutate(result)}>
                    {used ? <Check size={15} /> : <Plus size={15} />}
                    {used ? "已添加" : useImage.isPending && useImage.variables?.image === result.image ? "正在添加…" : "添加为参考"}
                  </Button>}
                </div>
              </li>;
            })}
          </ul>}
        {kind === "image" && !canAdd && <p className="series-library-hint" role="status">节点的参考图已满。</p>}
      </>}
    </div>
  </Modal>;
}
