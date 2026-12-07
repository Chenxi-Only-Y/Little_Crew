import { ChevronRight, FolderClosed, Pencil, Plus, Trash2 } from "lucide-react";import { useEffect, useState } from "react";
import { Button } from "../../shared/ui/primitives";
import type { ProjectEpisode } from "./projects";

type DeleteConfirmation = { episodeId?: string; text: string; error: string; onCancel: () => void; onConfirm: () => void };

function DeletePrompt({ label, confirmation }: { label: string; confirmation: DeleteConfirmation }) {
  return <div className="episode-delete-prompt" role="group" aria-label={`确认删除 ${label}`}>
    <p>{confirmation.text}</p>
    {confirmation.error && <p className="form-error" role="alert">{confirmation.error}</p>}
    <div className="form-actions">
      <Button type="button" variant="ghost" autoFocus onClick={confirmation.onCancel}>取消</Button>
      <Button type="button" className="episode-delete-confirm" onClick={confirmation.onConfirm}>删除</Button>
    </div>
  </div>;
}

export function ProjectFolder({ title, episodes, activeId, onOpen, onAdd, onOpenRun, onDelete, onDeleteProject, onRenameProject, onRenameEpisode, confirmation }: {
  title: string;
  episodes: ProjectEpisode[];
  activeId?: string;
  onOpen: (episode: ProjectEpisode) => void;
  onAdd?: () => void;
  onOpenRun?: (id: string) => void;
  onDelete?: (episode: ProjectEpisode) => void;
  onDeleteProject: () => void;
  onRenameProject?: () => void;
  onRenameEpisode?: (episode: ProjectEpisode) => void;
  confirmation?: DeleteConfirmation;
}) {
  const active = episodes.some(episode => episode.id === activeId);
  const [open, setOpen] = useState(active);
  useEffect(() => { if (active) setOpen(true); }, [active]);

  return <details className="project-folder" open={open} onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>
      <FolderClosed size={17} /><strong>{title}</strong><span>{episodes.length} 集</span>
      {onAdd && <Button type="button" variant="ghost" className="icon-button episode-add" aria-label={`在${title}新建单集`}
        title="新建单集" onClick={event => { event.preventDefault(); setOpen(true); onAdd(); }}><Plus size={15} /></Button>}
      <Button type="button" variant="ghost" className="icon-button episode-delete project-delete"
        aria-label={`删除项目 ${title}`} title="删除项目" onClick={event => {
          event.preventDefault();
          setOpen(true);
          onDeleteProject();
        }}><Trash2 size={15} /></Button>
      {onRenameProject && <Button type="button" variant="ghost" className="icon-button episode-delete"
        aria-label={`重命名项目 ${title}`} title="重命名项目" onClick={event => { event.preventDefault(); onRenameProject(); }}>
        <Pencil size={15} /></Button>}
      <ChevronRight size={14} />
    </summary>
    <div className="project-episodes">
      {confirmation && !confirmation.episodeId && <DeletePrompt label={`项目 ${title}`} confirmation={confirmation} />}
      {episodes.map(episode => <div className="project-episode" key={episode.id}>
        <div className="project-episode-row">
          <button type="button" className={"episode-row" + (activeId === episode.id ? " is-current" : "")}
            onClick={() => onOpen(episode)} aria-current={activeId === episode.id ? "page" : undefined}>
            <span className="episode-code">{episode.code}</span><span>{episode.title}</span>
          </button>
          {onRenameEpisode && <Button type="button" variant="ghost" className="icon-button episode-delete"
            aria-label={`重命名 ${episode.code} ${episode.title}`} title="重命名单集" onClick={() => onRenameEpisode(episode)}><Pencil size={15} /></Button>}
          {onDelete && <Button type="button" variant="ghost" className="icon-button episode-delete"
            aria-label={`删除 ${episode.code} ${episode.title}`} title="删除单集" onClick={() => onDelete(episode)}><Trash2 size={15} /></Button>}
        </div>
        {confirmation?.episodeId === episode.id && <DeletePrompt label={episode.code} confirmation={confirmation} />}
        {episode.runId && onOpenRun && <button type="button" className="project-episode-result" onClick={() => onOpenRun(episode.runId!)}>查看运行结果</button>}
      </div>)}
      {onAdd && <Button type="button" variant="ghost" className="project-add-episode" onClick={onAdd}><Plus size={13} />新建单集</Button>}
    </div>
  </details>;
}

