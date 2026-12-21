import { openWorkspaceLocation, withOpenDirector, useWorkspaceLocation } from "../../app/AppNavigation";

export function WorkspaceHomeLink() {
  const href = withOpenDirector("/", useWorkspaceLocation());
  return <a href={href} className="workspace-home" aria-label="返回首页" title="返回首页" onClick={event => {
    if (href === "/" || event.button || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    openWorkspaceLocation(href);
  }}>
    <img src="/little-crew-mark.png" alt="" width={42} height={42} />
  </a>;
}
