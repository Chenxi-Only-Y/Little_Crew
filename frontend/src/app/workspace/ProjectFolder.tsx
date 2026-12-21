import { ChevronRight, FolderClosed, Pencil, Plus, Trash2 } from "lucide-react";import { useEffect, useState } from "react";
import { Button } from "../../shared/ui/primitives";
import type { ProjectEpisode } from "./projects";
import { episodeLabel, seasonEpisodes, type Season } from "./seasons";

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

export function ProjectFolder({ title, seasons, episodes, activeId, onOpen, onAdd, onAddSeason, onRenameSeason, onOpenRun, onDelete, onDeleteProject, onRenameProject, onRenameEpisode, confirmation }: {
  title: string;
  episodes: ProjectEpisode[];
  activeId?: string;
  onOpen: (episode: ProjectEpisode) => void;
  seasons: Season[];
  onAdd: (season: Season) => void;
  onAddSeason: () => void;
  onRenameSeason: (season: Season) => void;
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
      <FolderClosed size={17} /><strong>{title}</strong><span>{seasons.length} 季 · {episodes.length} 集</span>
      <Button type="button" variant="ghost" className="icon-button episode-add" aria-label={`在${title}新建季`}
        title="新建季" onClick={event => { event.preventDefault(); setOpen(true); onAddSeason(); }}><Plus size={15} /></Button>
      <Button type="button" variant="ghost" className="icon-button episode-delete project-delete"
        aria-label={`删除作品 ${title}`} title="删除作品" onClick={event => {
          event.preventDefault();
          setOpen(true);
          onDeleteProject();
        }}><Trash2 size={15} /></Button>
      {onRenameProject && <Button type="button" variant="ghost" className="icon-button episode-delete"
        aria-label={`作品设置 ${title}`} title="作品设置" onClick={event => { event.preventDefault(); onRenameProject(); }}>
        <Pencil size={15} /></Button>}
      <ChevronRight size={14} />
    </summary>
    <div className="project-episodes">
      {confirmation && !confirmation.episodeId && <DeletePrompt label={`项目 ${title}`} confirmation={confirmation} />}
      {seasons.map(season => {
        const rows = seasonEpisodes(episodes, season.id);
        const current = rows.some(item => item.id === activeId || item.id === confirmation?.episodeId);
        return <details className="project-season" key={season.id} open={current || seasons.length === 1}>
          <summary><span>{season.id}</span><strong>{season.title}</strong><small>{rows.length} 集</small>
            <button type="button" aria-label={`重命名${season.title}`} title="重命名季"
              onClick={event => { event.preventDefault(); onRenameSeason(season); }}><Pencil size={13}/></button>
            <button type="button" aria-label={`在${season.title}新建单集`} title="新建单集"
              onClick={event => { event.preventDefault(); onAdd(season); }}><Plus size={15}/></button>
          </summary>
      {rows.map(episode => <div className="project-episode" key={episode.id}>
        <div className="project-episode-row">
          <button type="button" className={"episode-row" + (activeId === episode.id ? " is-current" : "")}
            onClick={() => onOpen(episode)} aria-current={activeId === episode.id ? "page" : undefined}>
            <span className="episode-code">{episodeLabel(episode.code, season.id)}</span><span>{episode.title}</span>
          </button>
          {onRenameEpisode && <Button type="button" variant="ghost" className="icon-button episode-delete"
            aria-label={`重命名 ${episode.code} ${episode.title}`} title="重命名单集" onClick={() => onRenameEpisode(episode)}><Pencil size={15} /></Button>}
          {onDelete && <Button type="button" variant="ghost" className="icon-button episode-delete"
            aria-label={`删除 ${episode.code} ${episode.title}`} title="删除单集" onClick={() => onDelete(episode)}><Trash2 size={15} /></Button>}
        </div>
        {confirmation?.episodeId === episode.id && <DeletePrompt label={episode.code} confirmation={confirmation} />}
        {episode.runId && onOpenRun && <button type="button" className="project-episode-result" onClick={() => onOpenRun(episode.runId!)}>查看运行结果</button>}
      </div>)}
      <Button type="button" variant="ghost" className="project-add-episode" onClick={() => onAdd(season)}><Plus size={13} />新建单集</Button>
        </details>;
      })}
      <Button type="button" variant="ghost" className="project-add-episode" onClick={onAddSeason}><Plus size={13} />新建季</Button>
    </div>
  </details>;
}

