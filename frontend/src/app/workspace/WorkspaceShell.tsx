import type { ReactNode, Ref } from "react";

export function WorkspaceShell({ header, children, shellRef }: {
  header: ReactNode; children: ReactNode; shellRef: Ref<HTMLElement>;
}) {
  return <main className="workspace-shell" ref={shellRef}>
    {header}
    <div className="workspace-stage">{children}</div>
  </main>;
}
