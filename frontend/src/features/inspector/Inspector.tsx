import { ArrowUpRight, Boxes, FileText } from "lucide-react";
import type { ReactNode } from "react";
import { statusLabel, type BoardItem } from "../../shared/workspace";
import { roleOperations } from "../crew/roles";

export function NodeDetails({ item, linked, onSelect, inputs, showDescription = true, children }: {
  item: BoardItem; linked: BoardItem[]; onSelect: (id: string) => void;
  inputs?: Array<{ id: string; title: string; version: string; image?: string }>;
  showDescription?: boolean;
  children?: ReactNode;
}) {
  const operations = roleOperations(item.roleId);
  return <details className="composer-details">
    <summary>{children ? "输入输出与节点详情" : "节点详情"}</summary>
    <div className="composer-detail-body">
      {children}
      {showDescription && item.description && <p>{item.description}</p>}
      <dl className="facts">
        <div><dt>{item.kind === "crew" && !item.executionChannel ? "部门" : "类型"}</dt><dd>{item.label}</dd></div>
        {item.roleId && !item.executionChannel && <div><dt>职位 ID</dt><dd>{item.roleId}</dd></div>}
        <div><dt>状态</dt><dd>{statusLabel[item.status]}</dd></div>
        {item.facts?.map(fact => <div key={fact.name}><dt>{fact.name}</dt><dd>{fact.value}</dd></div>)}
        <div><dt>节点 ID</dt><dd>{item.id}</dd></div>
      </dl>
      {!!operations?.length && <div className="role-operations">
        <h3>关联执行</h3>
        {operations.map(operation => <div key={operation.title}>
          <strong>{operation.title}</strong><p>{operation.detail}</p>
        </div>)}
      </div>}
      {!!inputs?.length && <div className="linked-items">
        <h3>输入版本</h3>
        {inputs.map(input => <button type="button" key={input.id} onClick={() => onSelect(input.id)}>
          {input.image ? <img src={input.image} alt="" className="input-reference-image" /> : <FileText size={14} />}
          <span>{input.title} · {input.version}</span><ArrowUpRight size={14} />
        </button>)}
      </div>}
      {linked.length > 0 && <div className="linked-items">
        <h3>关联节点</h3>
        {linked.map(node => <button type="button" key={node.id} onClick={() => onSelect(node.id)}>
          {node.kind === "crew" ? <Boxes size={15} /> : <FileText size={15} />}<span>{node.title}</span><ArrowUpRight size={14} />
        </button>)}
      </div>}
    </div>
  </details>;
}
