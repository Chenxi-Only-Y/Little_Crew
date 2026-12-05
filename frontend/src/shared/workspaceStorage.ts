/** Persistent keys shared by the workbench and its workspace archive. */
export const projectsStorageKey = "lc-workspace-projects:2";
export const enginePlanStorageKey = (id: string) => "lc-engine-plan:" + id;
export const canvasLayoutKey = (id: string) => "little-crew:canvas:2:" + id;
export const directorThreadStorageKey = (id: string) => "lc-director-thread:" + id;
