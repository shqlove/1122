export const wanModel = "wan3.0-video";

export function sceneMedia(item: any) {
  return !!(item.scene_sheet_id || item.qc_scene_sheet_id || item.project_id?.startsWith("scene-"));
}
export function mainMedia(item: any) {
  const derived = ["repair", "upscale", "external"];
  return sceneMedia(item) || item.model === wanModel || derived.includes(item.kind) || derived.includes(item.source_kind);
}
export function mainTask(task: any) {
  return !!task.scene_sheet_id || task.provider === "wan";
}

export function mediaScopeMatches(item: any, scope: string, scenes: any[]) {
  if (scope === "all" || scope === item.project_id) return true;
  return scenes.some(s => (s.id === item.project_id || s.id === "scene-" + item.scene_sheet_id || s.id === "scene-" + item.qc_scene_sheet_id) &&
    (scope === s.id || (s.batch_name && scope === "batch:" + s.batch_name)));
}

export function SceneOptions({scenes}: {scenes: any[]}) {
  const names = [...new Set<string>(scenes.map(s => s.batch_name).filter(Boolean))];
  return <>{scenes.map(s => <option key={s.id} value={s.id}>{s.name}</option>)}
    {names.map(n => <option key={n} value={"batch:" + n}>批次 · {n}</option>)}</>;
}

export function HistoryToggle({checked, onChange}: {checked: boolean; onChange: (value: boolean) => void}) {
  return <label className="check-label"><input type="checkbox" checked={checked} onChange={e => onChange(e.target.checked)}/>显示旧版剧集历史</label>;
}
