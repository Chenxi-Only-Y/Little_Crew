import type { ReactNode } from "react";

export function WorkspaceShell({ children, editing, hidden }: {
  children: ReactNode; editing?: boolean; hidden?: boolean;
}) {
  return <main className={editing ? "timeline-page" : "workspace-shell"} hidden={hidden}>
    <div className={editing ? undefined : "workspace-stage"}>{children}</div>
  </main>;
}
