import { Boxes, Plus, Search, Upload, X } from "lucide-react";
import { useState, type CSSProperties } from "react";
import { Button } from "../../shared/ui/primitives";
import type { BoardItem, Position } from "../../shared/workspace";
import { roleOperations, type CrewRole } from "./roles";
import { dependencyLabel } from "./dependencies";

export function RolePicker({ roles, placed, point, onChoose, onClose, downstream, outputs, insertion, onUpload, uploadLabel = "上传产物", onAddFrame, roleReasons }: {
  roles: CrewRole[]; placed: Set<string | undefined>; point: Position;
  onChoose: (id: string) => void; onClose: () => void;
  downstream?: { source: BoardItem; targets: BoardItem[]; choices?: Record<string, string | undefined>; onConnect: (id: string) => void };
  outputs?: { source: BoardItem; items: Array<{ type: string; label?: string }>; onCreate: (type: string) => void };
  insertion?: { path: string; details: Record<string, { label: string; output: string }> };
  onUpload?: () => void;
  uploadLabel?: string;
  onAddFrame?: () => void;
  roleReasons?: Record<string, string>;
}) {
  const [query, setQuery] = useState("");
  const includesQuery = (value: string) => value.toLowerCase().includes(query.trim().toLowerCase());
  const matches = roles.filter(role => includesQuery(role.title + " " + role.department + " " + role.id));
  const targets = downstream?.targets.filter(item => includesQuery(item.title + " " + item.label)) || [];
  const compatible = matches.filter(role => !roleReasons?.[role.id]);
  const others = matches.filter(role => roleReasons?.[role.id]);
  const departments = [...new Set(compatible.map(role => role.department))];
  const title = outputs ? "新建产物" : insertion ? "在线上插入职业" : downstream ? "连接下游" : "新建职业";
  const searchLabel = downstream ? "搜索可连接的节点或职业" : "搜索职业或部门";
  return <section className={outputs ? "role-picker role-picker--outputs glass" : "role-picker glass"} aria-label={title}
    style={{ "--picker-x": point.x + "px", "--picker-y": point.y + "px" } as CSSProperties}
    onKeyDown={event => {
      if (event.key === "Escape") { event.preventDefault(); onClose(); }
    }}>
    <header className="composer-heading"><Boxes size={16} /><strong>{title}</strong>
      <Button type="button" variant="ghost" className="composer-close icon-button" aria-label="关闭节点选择" onClick={onClose}><X size={16} /></Button>
    </header>
    {downstream && <p className="downstream-source" title={downstream.source.title}>来自 {downstream.source.title}</p>}
    {insertion && <p className="downstream-source">{insertion.path}</p>}
    {!outputs && <label className="role-search"><Search size={15} />
      <input autoFocus value={query} onChange={event => setQuery(event.target.value)} placeholder={searchLabel} aria-label={searchLabel}
        onKeyDown={event => {
          if (event.key !== "Enter" || compatible.length + targets.length !== 1) return;
          event.preventDefault();
          if (targets.length) downstream?.onConnect(targets[0].id);
          else onChoose(compatible[0].id);
        }} />
    </label>}
    <div className="role-picker-list">
      {outputs?.items.map(({ type, label }) => <button className="role-row" type="button" key={type} onClick={() => outputs.onCreate(type)}>
        <span>{label || roleOperations(outputs.source.roleId)?.find(step => step.artifact?.type === type)?.artifact?.label || dependencyLabel(type)}</span><Plus size={15} />
      </button>)}
      {outputs && !outputs.items.length && <p className="project-menu-note">此职业没有已声明的产物。</p>}
      {!!targets.length && <section className="role-picker-group">
        <h3>画布上的可连接节点</h3>
        {targets.map(item => <button key={item.id} className="role-row" type="button" onClick={() => downstream?.onConnect(item.id)}>
          <span className="role-choice"><strong>{item.title}</strong><small>{item.label}</small></span>
          <span className="role-choice-existing">连接</span>
        </button>)}
      </section>}
      {departments.map(department => <section className="role-picker-group" key={department}>
        <h3>{downstream ? "新建 · " + department : department}</h3>
        {compatible.filter(role => role.department === department).map(role => <button key={role.id} className="role-row" type="button" onClick={() => onChoose(role.id)}>
          <span className="role-choice"><strong>{role.title}</strong>
            <small>{insertion ? `产出 ${insertion.details[role.id]?.output || ""}`
              : downstream?.choices?.[role.id] ? `产出 ${dependencyLabel(downstream.choices[role.id]!)}` : role.summary}</small></span>
          {downstream || insertion ? <span className="role-choice-existing">{insertion?.details[role.id]?.label || "新建并连接"}</span>
            : placed.has(role.id) ? <span className="role-choice-existing">定位</span> : <Plus size={15} />}
        </button>)}
      </section>)}
      {!outputs && !compatible.length && !targets.length && <p className="project-menu-note">
        {query.trim() ? "没有可直接连接的匹配项" : insertion ? "没有可插入的职业" : downstream ? "当前没有更多直接接收此产物的节点" : "没有匹配的节点"}
      </p>}
      {!!others.length && <section className="role-picker-group">
        <h3>{insertion ? "无法插入这条线" : "其他职业"}</h3>
        {others.map(role => <button key={role.id} className="role-row" type="button" disabled={!!insertion} onClick={() => onChoose(role.id)}>
          <span className="role-choice"><strong>{role.title}</strong><small>{roleReasons?.[role.id]}</small></span>
          {!insertion && <span className="role-choice-existing">仅添加</span>}
        </button>)}
      </section>}
    </div>
    {onUpload && <Button variant="ghost" className="role-picker-upload" onClick={onUpload}><Upload size={15} />{uploadLabel}</Button>}
    {onAddFrame && <Button variant="ghost" className="role-picker-upload" onClick={onAddFrame}><Plus size={15} />添加首帧</Button>}
  </section>;
}
