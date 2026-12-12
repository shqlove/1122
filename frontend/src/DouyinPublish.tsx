import { useCallback, useEffect, useId, useRef, useState, type ReactNode } from "react";
import { ChevronDown, RefreshCw } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { api } from "./lib/api";
import { PublishQueue } from "./PublishQueue";
import { ReviewCard, type PendingReview } from "./PublicationReview";

type Mode = "prepare" | "publish";
type Phone = {
  slot: string; suffix: string; online: boolean; has_target: boolean; distribution_batch_id: string | null;
  uploaded?:string[]; draft_count?:number; pending_count?:number; published_count: number; ready_sha256?: string; operation?: string; target_file: string; target_status: string; target_note: string; verify_job_id?: string;
};
type Probe = {slot:string; online:boolean; ok:boolean; width:number; height:number; preview_url?:string; message:string};
type Result = {
  step?:string; step_label?:string; generated?:boolean; has_cover_preview?:boolean; has_prepared_preview?:boolean; cover_from_picker?:boolean;
  publish_plan?: { title: string; caption: string; hashtags: string[]; publish_mode: "public" | "draft" | "scheduled"; schedule_at: string };
  slot: string; status: string; account?: string; video?: string; source?: string; detail?: string; updated?: number;
};
type Batch = {
  id: string; mode: Mode; status: "running" | "finished" | "interrupted"; created: number; rows: Result[];
  confirmable?: boolean; warning_token?:string;
  warnings?: {slot:string; reasons:string[]; previous_slot:string; account:string; title:string; caption:string; time?:number}[];
};
type PublishState = { phones: Phone[]; pending_reviews?: PendingReview[]; batch: Batch | null; distribution_batch_id?:string; error: string; busy?: boolean };
const modeLabels = {public: "公开发布", draft: "存草稿", scheduled: "定时发布"};

const labels: Record<string, string> = {
  running: "检查中",
  ready: "可发布 · 已选片",
  stale: "需要重新检查",
  preparing_publish: "正在设置发布",
  armed: "发布设置已核对",
  submission_unknown: "已尝试提交 · 待核查",
  already_published: "已发布过",
  published: "已发布",
  scheduled: "已定时",
  draft_saved: "已存草稿",
  reviewing: "已提交 · 审核中",
  blocked: "暂不可发布",
  offline: "离线",
  failed: "处理失败",
};

const steps = ["preflight", "usb_verified", "checking_account", "selecting_video", "ready", "entering_publish", "typing_copy", "armed", "submitting", "verifying_post", "complete"];

function PickerImages({id, row}: {id:string; row:Result}) {
  const [urls, setUrls] = useState<(string|null)[]>([]);
  const [error, setError] = useState("");
  useEffect(() => {
    let active = true;
    setUrls([]); setError("");
    Promise.all([row.has_cover_preview ? api("douyin_publish_preview", id, row.slot, "cover") : null,
                 row.has_prepared_preview ? api("douyin_publish_preview", id, row.slot, "prepared") : null])
      .then(result => {if (active) setUrls(result);}).catch(e => {if (active) setError(String(e));});
    return () => {active=false;};
  }, [id, row.slot, row.has_cover_preview, row.has_prepared_preview]);
  return <div className="picker-images">{[row.cover_from_picker ? "已选视频缩略图" : "目标成片封面","手机选片页"].map((title,i) =>
    <figure key={title}><figcaption>{title}</figcaption>{urls[i] ? <img src={urls[i]!} alt={title}/> : <small>暂无预览</small>}</figure>)}
    {error && <small role="alert">{error}</small>}</div>;
}

function PublishRow({ row, batch }: { row: Result; batch:Batch }) {
  const plan = row.publish_plan;
  const isBlocked = ["blocked", "failed", "offline", "stale"].includes(row.status);
  const hasDetails = row.source || row.updated || (!isBlocked && (row.detail?.length ?? 0) > 45);
  const summary = <span className="flex min-w-0 flex-1 flex-wrap items-center gap-x-3 gap-y-1">
    <strong>{row.slot} 号 iPhone</strong>
    <Badge variant={["blocked", "failed"].includes(row.status) ? "destructive" : "secondary"}>
      {labels[row.status] || row.status}
    </Badge>
    {row.account && <span className="max-w-full break-all text-xs">抖音账号 {row.account}</span>}
    {row.video && <span className="max-w-full break-all text-xs">视频 {row.video}</span>}
    {row.detail && <span className={`muted min-w-0 max-w-full text-xs ${isBlocked ? "whitespace-normal break-words" : "truncate group-open:whitespace-normal group-open:break-all"}`}
      title={row.detail}>{row.detail}</span>}
  </span>;
  return <li className="min-w-0 py-2">
    {row.step && row.step_label && <div className="row"><progress aria-label={row.slot+" 号发布步骤"} max={steps.length}
      value={steps.indexOf(row.step)+1}/><small>{row.step_label}</small></div>}
    {hasDetails ? <details className="group min-w-0">
      <summary className="flex min-w-0 cursor-pointer list-none items-center justify-between gap-2 [&::-webkit-details-marker]:hidden">
        {summary}
        <span className="muted flex shrink-0 items-center gap-1 text-xs">
          详情 <ChevronDown size={13} className="group-open:rotate-180" aria-hidden="true" />
        </span>
      </summary>
      <div className="mt-2 flex flex-wrap items-center gap-x-4 gap-y-1 text-xs">
        {row.source && <span className="muted min-w-0 max-w-full break-all">工作台成片 {row.source}</span>}
        {!!row.updated && <time className="muted" dateTime={new Date(row.updated * 1000).toISOString()}>
          {new Date(row.updated * 1000).toLocaleTimeString("zh-CN", { hour12: false })}
        </time>}
      </div>
    </details> : summary}
    {row.status === "ready" && batch.status === "finished" && <>
      <PickerImages id={batch.id} row={row}/>
      <p className="text-xs">{row.generated ? "需声明内容由 AI 生成" : "无 AI 生成标记"}{!plan && " · 立即公开 · 文案留空"}</p></>}
    {plan && <p className="text-xs break-all">
      {modeLabels[plan.publish_mode]} {plan.schedule_at}
      {plan.title && ` · 标题 ${plan.title}`}{plan.caption && ` · 文案 ${plan.caption}`}{plan.hashtags.length > 0 && ` · ${plan.hashtags.join(" ")}`}
    </p>}
  </li>;
}

export function DouyinPublish({ connected, children, peerBusy = false, onOwnBusy, openCenter, report }: {
  openCenter: (slot:string, status:string)=>void; report?:string;
  connected: boolean; children?: ReactNode; peerBusy?: boolean; onOwnBusy?: (busy: boolean) => void;
}) {
  const [state, setState] = useState<PublishState | null>(null);
  const [actionError, setActionError] = useState("");
  const [refreshError, setRefreshError] = useState("");
  const [starting, setStarting] = useState(false);
  const [queueBusy, setQueueBusy] = useState(false);
  const [probeBusy, setProbeBusy] = useState(false);
  const [probes, setProbes] = useState<Probe[]>([]);
  const [selection, setSelection] = useState<Record<string, {key:string; checked:boolean}>>({});
  const [muted, setMuted] = useState(() => {try {return localStorage.getItem("douyin-preflight-muted") === "1";} catch {return false;}});
  const audio = useRef<AudioContext | null>(null);
  const previous = useRef<{id:string; status:string} | null>(null);
  const announced = useRef("");
  function enableAudio() {
    try {audio.current ??= new AudioContext(); void audio.current.resume().catch(() => {});} catch {}
  }
  useEffect(() => () => {void audio.current?.close().catch(() => {}); audio.current=null;}, []);
  const [awaitingCleanupState, setAwaitingCleanupState] = useState(false);
  const [openReportId, setOpenReportId] = useState<string | null>(report || null);
  const [accepted,setAccepted] = useState("");
  const startingRef = useRef(false);
  const currentRequest = useRef(0);
  const reportId = useId();

  const refresh = useCallback(async () => {
    const request = ++currentRequest.current;
    try {
      const next: PublishState = await api("douyin_publish_state");
      if (request === currentRequest.current) {
        setState(next);
        setRefreshError("");
        if (next.batch?.status === "running") setOpenReportId(next.batch.id);
      }
    } catch (e) {
      if (request === currentRequest.current) {
        setRefreshError(String(e));
      }
    }
  }, []);

  useEffect(() => {
    if (!connected) return;
    void refresh();
    return () => { ++currentRequest.current; };
  }, [connected, refresh]);

  const batch = state?.batch;
  const publishRunning = batch?.status === "running";
  const phoneBusy = !!state?.busy;
  const occupied = (state?.phones ?? []).filter(p=>p.operation).map(p=>p.slot);
  const hasOccupied = occupied.length > 0;
  const ownBusy = starting || queueBusy || probeBusy || publishRunning;
  useEffect(() => { onOwnBusy?.(ownBusy); }, [onOwnBusy, ownBusy]);

  useEffect(() => {
    if (peerBusy) {
      setAwaitingCleanupState(true);
      return;
    }
    if (!connected || !awaitingCleanupState) return;
    let active = true;
    void refresh().finally(() => { if (active) setAwaitingCleanupState(false); });
    return () => { active = false; };
  }, [connected, peerBusy, awaitingCleanupState, refresh]);

  useEffect(() => {
    if (!(starting || publishRunning || phoneBusy || hasOccupied)) return;
    let active = true;
    let timer: ReturnType<typeof setTimeout>;
    function schedule() {
      timer = setTimeout(async () => {
        await refresh();
        if (active) schedule();
      }, 2200);
    }
    schedule();
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [starting, publishRunning, phoneBusy, hasOccupied, refresh]);

  const phones = state?.phones ?? [];
  const selectionKey = (p:Phone) => JSON.stringify([p.distribution_batch_id, p.target_status, p.online]);
  const selected = phones.filter(p=>p.online && !p.operation && (selection[p.slot]?.key === selectionKey(p)
    ? selection[p.slot].checked : p.has_target)).map(p=>p.slot);
  const onlineCount = phones.filter(phone => phone.online).length;
  const ready = batch?.rows.filter(row => row.status === "ready") ?? [];
  const readyCount = ready.length;
  const modes = new Set(ready.map(row => row.publish_plan?.publish_mode ?? "public"));
  const confirmAction = modes.size === 1 ? modeLabels[ready[0].publish_plan?.publish_mode ?? "public"] : "按清单执行";
  const busy = ownBusy || phoneBusy || peerBusy || awaitingCleanupState;
  const canConfirm = batch?.status === "finished" && (batch.mode === "prepare" || batch.confirmable === true) && batch.confirmable !== false && readyCount > 0;
  useEffect(() => {
    if (batch?.mode === "prepare" && previous.current?.id === batch.id && previous.current.status === "running"
      && canConfirm && batch.id !== announced.current && !muted && audio.current?.state === "running") {
      announced.current = batch.id;
      const ctx=audio.current, tone=ctx.createOscillator(), gain=ctx.createGain();
      tone.frequency.value=740; gain.gain.setValueAtTime(.06,ctx.currentTime);
      gain.gain.exponentialRampToValueAtTime(.001,ctx.currentTime+.18);
      tone.connect(gain); gain.connect(ctx.destination); tone.start(); tone.stop(ctx.currentTime+.18);
    }
    previous.current = batch ? {id:batch.id,status:batch.status} : null;
  }, [batch, canConfirm, muted]);
  const reportOpen = !!batch && (publishRunning || openReportId === batch.id);
  async function run(action: () => Promise<Batch | void>) {
    if (!connected || busy || startingRef.current) return;
    startingRef.current = true;
    onOwnBusy?.(true);
    setStarting(true);
    setActionError("");
    try {
      const started = await action();
      if (started) {
        if (started.mode === "prepare" && started.status === "running") previous.current = {id:started.id,status:"running"};
        setOpenReportId(started.id);
      }
    } catch (e) {
      setActionError(String(e));
    } finally {
      await refresh();
      startingRef.current = false;
      setStarting(false);
    }
  }

  const error = actionError || refreshError || state?.error;
  return <div className="grid min-w-0 grid-cols-1 gap-3">
    <PublishQueue openCenter={openCenter} phones={phones} occupied={occupied} connected={connected} disabled={!connected || busy} onBusy={setQueueBusy} onDispatch={refresh}/>
    <Card>
      <CardContent className="flex flex-wrap items-center gap-x-3 gap-y-2 px-3 py-2">
        <Button size="sm" disabled={!connected || busy || !selected.length} onClick={() => {if (!muted) enableAudio(); void run(() => api("douyin_publish_start", selected));}}>
          抖音发布
        </Button>
        <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-2">
          {state && <Badge variant="secondary">{onlineCount} 台在线 / {phones.length} 台已绑定</Badge>}
          {!state && !error && connected && <span role="status" className="muted text-xs">正在读取已绑定的手机…</span>}
          {!!phones.length && <ul className="flex flex-wrap gap-1" aria-label="已绑定的手机">
            {phones.map(phone => <li key={phone.slot} className="flex max-w-full flex-wrap items-center gap-x-2" title={`iPhone 尾号 ${phone.suffix}`}>
              <label><input type="checkbox" aria-label={"选择 "+phone.slot+" 号发布"} checked={selected.includes(phone.slot)}
                disabled={!phone.online || busy || !!phone.operation} onChange={e => {
                  const checked = e.target.checked;
                  setSelection(prev=>({...prev,[phone.slot]:{key:selectionKey(phone),checked}}));
                }}/>
                {phone.slot} 号 · {phone.online ? "在线" : "离线"}{phone.operation && " · " + phone.operation + "中"}</label>
              <span className="muted min-w-0 break-all text-xs" title={phone.target_file}>
                {phone.target_note}{phone.target_file && `：${phone.target_file}`}
              </span>
              {phone.target_status === "verify" && phone.verify_job_id && <Button size="sm" variant="outline"
                disabled={!connected || !phone.online || busy || !!phone.operation} onClick={() => void run(async () => {
                  const job = await api("phone_distribution_resume", phone.verify_job_id, false);
                  if (job.phase !== "done") setActionError(phone.slot + " 号：" + job.detail);
                })}>复核手机</Button>}
            </li>)}
          </ul>}
        </div>
        <span className="muted text-xs">快速预检使用最近一次分发。点上方统计可指定其他作品，已传记录需再次核对 USB。</span>
        {(peerBusy || phoneBusy) && !publishRunning && <Badge variant="outline" role="status">手机操作进行中</Badge>}
        {state && <Button size="icon" variant="ghost" className="h-8 w-8" aria-label="刷新设备" disabled={busy}
          onClick={() => void refresh()}><RefreshCw aria-hidden="true" /></Button>}
        <Button size="sm" variant="outline" disabled={!connected || busy} onClick={async()=>{
          setProbeBusy(true); setActionError(""); setProbes([]);
          try {setProbes(await api("douyin_probe_screens"));} catch(e){setActionError(String(e));} finally {setProbeBusy(false);}
        }}>测投屏截图</Button>
        <label><input type="checkbox" checked={muted} onChange={e=>{setMuted(e.target.checked);
          try {localStorage.setItem("douyin-preflight-muted", e.target.checked?"1":"0");} catch { /* Session setting still applies. */ }
          if(!e.target.checked) enableAudio();}}/>预检提示音静音</label>
        {probes.map(p=><figure key={p.slot}><figcaption>{p.slot} 号 · {p.message} {p.width>0 && p.width+"×"+p.height}</figcaption>
          {p.preview_url && <img width={88} src={p.preview_url} alt={p.slot+" 号投屏截图"}/>}</figure>)}
        {error && <p className="notice error basis-full" role="alert">{error}</p>}
      </CardContent>
    </Card>
    {state?.pending_reviews?.map(row => <ReviewCard key={row.batch_id+row.slot+row.revision}
      row={row} disabled={!connected || busy || !phones.some(p=>p.slot===row.slot && p.online && !p.operation)}
      refresh={refresh}/>)}
    {children}
    {(batch || starting) && <Card className="min-w-0">
      <CardContent className="px-3 py-2">
        <section aria-label="抖音发布进度">
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1 pb-1">
            <h3 className="text-sm">{batch?.mode === "publish" ? "发布结果" : "发布前检查"}</h3>
            {(starting || publishRunning) && <Badge variant="secondary" role="status">处理中</Badge>}
            {!!batch?.created && <time className="muted text-xs" dateTime={new Date(batch.created * 1000).toISOString()}>
              {new Date(batch.created * 1000).toLocaleString("zh-CN", { hour12: false })}
            </time>}
            {batch && !(starting || publishRunning) && <Button size="sm" variant="ghost" className="ml-auto"
              aria-expanded={reportOpen} aria-controls={reportId}
              onClick={() => setOpenReportId(reportOpen ? null : batch.id)}>
              {reportOpen ? "收起发布报告" : "展开上次发布报告"}
              <ChevronDown size={14} className={reportOpen ? "rotate-180" : ""} aria-hidden="true" />
            </Button>}
          </div>
          <div id={reportId} hidden={!reportOpen}>
            {reportOpen && <>
              <ul className="divide-y" aria-live="polite">
                {batch?.rows.map(row => <PublishRow key={row.slot} row={row} batch={batch} />)}
              </ul>
              {batch && canConfirm && <div className="flex flex-wrap items-center gap-2 border-t pt-2">
                {batch.warning_token && <div className="notice basis-full text-sm">
                  <strong>内容相似提醒</strong>
                  {batch.warnings?.map((w,i)=><p className="break-all" key={i}>{w.slot} 号 · {w.reasons.join("、")}｜
                    {w.previous_slot} 号 {w.account} · {w.time ? new Date(w.time*1000).toLocaleDateString("zh-CN"):"同批次"} 《{w.title}》 {w.caption}</p>)}
                  <label><input type="checkbox" checked={accepted===batch.warning_token}
                    onChange={e=>setAccepted(e.target.checked?batch.warning_token!:"")}/> 已核对相似作品，仍按本次计划执行</label>
                </div>}
                <Button size="sm" disabled={busy || !!refreshError || (!!batch.warning_token && batch.warning_token!==accepted) || ready.some(row=>occupied.includes(row.slot))}
                  onClick={() => void run(() => batch.warning_token
                    ? api("douyin_publish_confirm",batch.id,false,batch.warning_token)
                    : api("douyin_publish_confirm", batch.id))}>
                  确认{confirmAction} {readyCount} 台
                </Button>
              </div>}
            </>}
          </div>
        </section>
      </CardContent>
    </Card>}
  </div>;
}
