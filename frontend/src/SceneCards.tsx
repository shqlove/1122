import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Dialog, DialogContent, DialogTitle } from "@/components/ui/dialog";
import { api } from "./lib/api";
import type { Asset, Sheet } from "./SceneStudio";

export const slots = [
  ["a_image", "主角三视图", "image"], ["b_image", "配角三视图", "image"],
  ["scene_image", "统一场景图", "image"], ["a_audio", "主角音色", "audio"],
  ["b_audio", "配角音色", "audio"],
] as const;

export type Timing = {seconds: number; segments: number} | null;

const previews = new Map<string, Promise<string>>();
function previewUrl(id: string): Promise<string> {
  const cached = previews.get(id);
  if (cached) return cached;
  const request = api("scene_preview", id).catch(error => {
    previews.delete(id);
    throw error;
  });
  previews.set(id, request);
  return request;
}

export function useScenePreview(id?: string) {
  const [result, setResult] = useState({id: "", url: "", error: ""});
  useEffect(() => {
    if (!id) return;
    let active = true;
    previewUrl(id).then(url => { if (active) setResult({id, url, error: ""}); })
      .catch(error => { if (active) setResult({id, url: "", error: String(error)}); });
    return () => { active = false; };
  }, [id]);
  return result.id === id ? result : {url: "", error: ""};
}

function Preview({asset, onZoom}: {asset: Asset; onZoom?: () => void}) {
  const {url, error} = useScenePreview(asset.asset_id);
  if (!url) return <span className="muted">{error || "载入预览…"}</span>;
  if (asset.kind === "audio") return <audio controls preload="none" aria-label={asset.name} src={url}/>;
  const img = <img src={url} alt={asset.name}/>;
  return onZoom ? <button className="scene-thumb" aria-label={`查看大图 · ${asset.name}`} onClick={onZoom}>{img}</button> : img;
}

function reviewState(sheet: Sheet, key: string, asset?: Asset) {
  if (!asset) return "缺素材";
  const review = sheet.asset_reviews?.[key];
  return asset.verified || (review?.verified && review.sha256 === asset.asset_id) ? "已核对" : "待核对";
}

function SheetCard({sheet, timing, byId, editing, selected, toggle, open, archive, zoom}: {
  sheet: Sheet; timing?: Timing; byId: Map<string, Asset>; editing: boolean; selected: boolean;
  toggle: () => void; open: () => void; archive: () => void; zoom: (id: string) => void;
}) {
  const [expanded, setExpanded] = useState(false);
  const required = slots.filter(([key]) => key !== "b_audio" || sheet.include_b_audio);
  const states = required.map(([key]) => reviewState(sheet, key, byId.get(sheet.assets[key])));
  const pending = states.filter(s => s === "待核对").length;
  const status = states.includes("缺素材") ? "缺素材" : pending ? `${pending} 项待核对` : `${states.length}/${states.length} 已核对`;
  const copy = sheet.source_copy?.final?.trim() || sheet.shots.map(s => s.text).join("\n").trim();
  return <article className={`scene-card${editing ? " editing" : ""}`} aria-label={sheet.name}>
    <header><div className="row wrap"><input type="checkbox" aria-label={`勾选 ${sheet.name}`} checked={selected} onChange={toggle}/>
      <h3>{sheet.name}</h3><Badge variant="secondary">{sheet.batch_name || "未分组"}</Badge>{sheet.archived && <Badge variant="outline">已归档</Badge>}</div>
      <div className="row between wrap"><small>{sheet.channel === "wan" ? "万相 3.0" : "优云智算 H3"} · {sheet.resolution} · {sheet.ratio} · v{sheet.revision}</small>
        <span className="review-badge" data-state={states.includes("缺素材") ? "missing" : pending ? "pending" : "verified"}>{status}</span></div></header>
    <div className="scene-triptych">{slots.slice(0,3).map(([key,label]) => {
      const asset = byId.get(sheet.assets[key]);
      return <figure key={key}>{asset ? <Preview asset={asset} onZoom={() => zoom(asset.asset_id)}/> : <div className="missing-thumb">缺素材</div>}
        <figcaption><b>{label}</b> · {reviewState(sheet,key,asset)}<small title={asset?.name}>{asset?.name || "尚未绑定"}</small></figcaption></figure>;
    })}</div>
    <p className={expanded ? "scene-copy expanded" : "scene-copy"}>{copy || "尚无口播文案"}</p>
    <div className="row between wrap"><small>净字数 {Array.from(copy.replace(/[\p{P}\s]/gu, "")).length} · {sheet.shots.length} 镜 · {timing ? `约 ${timing.seconds.toFixed(1)} 秒 · ${timing.segments} 段` : "分段待校验"}</small>
      {copy && <button className="text-action" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>{expanded ? "收起全文" : "展开全文"}</button>}</div>
    <div className="scene-voices">{slots.slice(3).map(([key,label]) => {
      const asset = byId.get(sheet.assets[key]);
      return <small key={key}>{label} · {asset?.name || "未绑定"} · {key === "b_audio" && !sheet.include_b_audio ? "未启用" : reviewState(sheet,key,asset)}</small>;
    })}</div>
    <footer className="row wrap"><Button variant="outline" size="sm" onClick={open}>查看 / 编辑分镜</Button>
      <Button variant="ghost" size="sm" onClick={archive}>{sheet.archived ? "恢复出历史" : "归档到历史"}</Button></footer>
  </article>;
}

export function SceneCards({visible, timings, assets, editingId, selected, toggle, open, archive, verify, busy}: {
  visible: Sheet[]; timings: Record<string, Timing>; assets: Asset[]; editingId?: string; selected: string[];
  toggle: (id: string) => void; open: (s: Sheet) => void; archive: (s: Sheet) => void; verify: (id: string) => void; busy: boolean;
}) {
  const [zoomId, setZoomId] = useState("");
  const [showAll, setShowAll] = useState(false);
  const byId = new Map(assets.map(a => [a.asset_id, a]));
  const usage = new Map<string, {sheets: Set<string>; roles: Set<string>}>();
  const groups = new Map<string, Sheet[]>();
  for (const sheet of visible) {
    const group = sheet.batch_name || "未分组";
    if (!groups.has(group)) groups.set(group, []);
    groups.get(group)!.push(sheet);
    for (const [key,role] of slots) {
      const id = sheet.assets[key];
      if (!id) continue;
      if (!usage.has(id)) usage.set(id, {sheets: new Set(), roles: new Set()});
      usage.get(id)!.sheets.add(sheet.id);
      usage.get(id)!.roles.add(role);
    }
  }
  const refs = [...usage].sort(([a],[b]) => Number(!!byId.get(a)?.verified) - Number(!!byId.get(b)?.verified));
  const pending = refs.filter(([id]) => !byId.get(id)?.verified).length;
  useEffect(() => { setShowAll(false); }, [pending]);
  const zoom = byId.get(zoomId);
  return <>
    {!!refs.length && <div className="scene-review" aria-label="当前批次素材核对">
      <div className="row between wrap">{pending ? <strong>素材一键核对 · {pending} 项待核对</strong> : <><strong className="verified-text">当前列表全部 {refs.length} 项素材已核对通过</strong>
        <Button size="sm" variant="ghost" onClick={() => setShowAll(!showAll)}>{showAll ? "收起素材" : "展开查看素材"}</Button></>}</div>
      {(pending > 0 || showAll) && <div className="review-grid">{refs.map(([id, ref]) => {
        const asset = byId.get(id);
        return <div className="review-item" key={id}>
          {asset && <Preview asset={asset} onZoom={() => setZoomId(id)}/>}
          <b>{asset?.name || "素材缺失"}</b>{asset && !asset.verified && <small className="review-badge" data-state="pending">待核对</small>}<small>{[...ref.roles].join(" / ")} · 用于 {ref.sheets.size} 条</small>
          <div className="row wrap">{asset?.kind === "image" && <Button size="sm" variant="ghost" onClick={() => setZoomId(id)}>查看大图</Button>}
            {asset?.verified ? <small className="verified-text">已核对</small> : <Button size="sm" disabled={!asset || busy} onClick={() => verify(id)}>核对通过</Button>}</div>
        </div>;
      })}</div>}
    </div>}
    {[...groups].map(([name, rows]) => <div key={name}><h2>{name} <small>· {rows.length} 张</small></h2>
      <div className="scene-wall">{rows.map(sheet => <SheetCard key={sheet.id} sheet={sheet} timing={timings[sheet.id]} byId={byId} editing={editingId === sheet.id}
        selected={selected.includes(sheet.id)} toggle={() => toggle(sheet.id)} open={() => open(sheet)} archive={() => archive(sheet)} zoom={setZoomId}/>)}</div></div>)}
    {!visible.length && <p className="muted">当前列表没有制作单。</p>}
    {zoom && <Dialog open onOpenChange={v => {if (!v) setZoomId("");}}><DialogContent className="scene-lightbox" aria-describedby={undefined}>
      <DialogTitle>{zoom.name}</DialogTitle><Preview asset={zoom}/>
      {zoom.verified ? <span className="verified-text">已核对</span> : <Button disabled={busy} onClick={() => verify(zoomId)}>核对通过</Button>}
    </DialogContent></Dialog>}
  </>;
}
