import { useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { api } from "./lib/api";

const lip = { ok: "口型同步", wrong_speaker: "开口人错误", offset: "音画错位" };
const verdict = {
  attention: "需处理",
  pass: "通过",
  repair_audio: "局部修音",
  regenerate_segment: "重出单段",
};
const dimensions = {
  voice_conclusion: "角色音色",
  lines_conclusion: "台词准确度",
  lips_conclusion: "嘴形口型",
  splice_conclusion: "拼接接头",
};
const summary = { pending: "待复核", pass: "通过", needs_work: "需处理" };
const options = (values: Record<string, string>) =>
  Object.entries(values).map(([k, v]) => (
    <option key={k} value={k}>
      {v}
    </option>
  ));

function Choice({ label, value, values, change }: any) {
  return (
    <label className="field">
      <span>{label}</span>
      <select
        className="select"
        value={value}
        onChange={(e) => change(e.target.value)}
      >
        {options(values)}
      </select>
    </label>
  );
}

export function SceneQcPanel({
  targetId,
  items,
  refresh,
  openVersion,
  addToPost,
}: any) {
  const [state, setState] = useState<any>(null),
    [record, setRecord] = useState<any>(null);
  const [busy, setBusy] = useState(""),
    [message, setMessage] = useState(""),
    [dirty, setDirty] = useState(false);
  const [url, setUrl] = useState(""),
    [frames, setFrames] = useState<any[]>([]);
  const [lineId, setLineId] = useState(""),
    [refKind, setRefKind] = useState("window");
  const [model, setModel] = useState("indextts2"),
    [speed, setSpeed] = useState("1.2");
  const [refStart, setRefStart] = useState("0"),
    [refEnd, setRefEnd] = useState("2"),
    [emotion, setEmotion] = useState("");
  const [quote, setQuote] = useState<any>(null),
    [created, setCreated] = useState<any>(null);
  const [compareUrl, setCompareUrl] = useState(""),
    [point, setPoint] = useState(0);
  const player = useRef<HTMLVideoElement>(null);
  const running = useRef(false);
  const [checked, setChecked] = useState<string[]>([]);
  const [batchRef, setBatchRef] = useState("auto");
  const [batchQuote, setBatchQuote] = useState<any>(null);
  useEffect(() => {
    let live = true;
    Promise.all([api("qc_state", targetId), api("workbench_media", targetId)])
      .then(([data, media]) => {
        if (live) {
          setState(data);
          setRecord(data.record);
          setRefKind(data.record.scene_sheet_id ? "a_audio" : "window");
          setQuote(null);
          setUrl(media.url);
        }
      })
      .catch((e) => live && setMessage(String(e)));
    return () => {
      live = false;
    };
  }, [targetId]);

  async function run(label: string, fn: () => Promise<void>) {
    if (running.current) return;
    running.current = true;
    setBusy(label);
    setMessage("");
    try {
      await fn();
    } catch (e) {
      setMessage(String(e));
    } finally {
      running.current = false;
      setBusy("");
    }
  }
  if (!record)
    return <p role="status">{message || "正在读取原片与质检台账…"}</p>;
  const target = state.target;
  const update = (patch: any) => {
    if ("scene_sheet_id" in patch) setRefKind(patch.scene_sheet_id ? "a_audio" : "window");
    setRecord({ ...record, ...patch });
    setDirty(true);
    setMessage("");
    setQuote(null);
  };
  const editLine = (id: string, patch: any) =>
    update({
      lines: record.lines.map((r: any) =>
        r.id === id ? { ...r, ...patch } : r,
      ),
    });
  const repairs = record.lines.filter((r: any) => r.status === "repair_audio");
  const sheet = state.sheets.find((s:any) => s.id === record.scene_sheet_id);
  const speakers = record.scene_sheet_id === state.record.scene_sheet_id ? state.speakers : null;
  const roleName = (side:string) => speakers?.[side] || sheet?.[side+"_name"];
  const selected = repairs.filter((r:any)=>checked.includes(r.id));
  const batchItems = selected.map((r:any)=>{
    let slot = batchRef;
    if (slot === "auto") {
      if (!record.scene_sheet_id) slot = "window";
      else if (r.expected_speaker === roleName("b") || r.expected_speaker === "B") slot = "b_audio";
      else if (r.expected_speaker === roleName("a") || r.expected_speaker === "A") slot = "a_audio";
      else slot = "";
    }
    return {start:r.start,end:r.end,text:r.expected_text,model,speed:Number(speed),emotion,
      ref_source:slot==="window"?{kind:"window",ref_start:Number(refStart),ref_end:Number(refEnd)}:{kind:"sheet",slot}};
  });
  const batchSignature = JSON.stringify([targetId,record.revision,batchItems]);
  const validBatch = !dirty && batchQuote?.signature === batchSignature;
  async function applyBatch(q:any) {
    try {
      await showNew(await api("repair_audio_batch_apply", q.batch_quote_id, q.total_credits));
      setBatchQuote(null);
      setChecked([]);
    } finally {
      const latest = await api("qc_state", targetId);
      setState(latest);
    }
  }
  const line = repairs.find((r: any) => r.id === lineId) || repairs[0];
  const versions = items.filter(
    (v: any) =>
      v.available &&
      !v.trashed &&
      (v.parent_id === targetId || v.id === target.parent_id),
  );
  const high =
    created?.kind === "upscale"
      ? created
      : versions.find(
          (v: any) => v.kind === "upscale" && v.parent_id === targetId,
        );
  async function inspect(t: number) {
    const center = Math.max(0, Math.min(t, target.duration));
    if (player.current) player.current.currentTime = center;
    const times = [
      ...new Set(
        [-0.5, -0.25, 0, 0.25, 0.5].map((d) =>
          Math.min(Math.max(0, target.duration - 0.000001), Math.max(0, center + d)),
        ),
      ),
    ];
    setFrames(await api("qc_extract_frames", targetId, times));
  }
  async function showNew(item: any) {
    if (!item) return;
    setCreated(item);
    setCompareUrl("");
    setQuote(null);
    await refresh(true);
    setCompareUrl((await api("workbench_media", item.id)).url);
  }
  async function apply(q: any) {
    await showNew(await api("repair_audio_apply", q.quote_id, q.credits));
    setState({
      ...state,
      pending_repairs: state.pending_repairs.filter(
        (p: any) => p.quote_id !== q.quote_id,
      ),
    });
  }
  return (
    <fieldset disabled={!!busy} className="qc-panel" aria-busy={!!busy}>
      <section>
        <h3>视频播放与关键帧</h3>
        <p>
          {target.project_name} · {target.label || "分段原片"} ·{" "}
          {target.resolution} · {target.duration.toFixed(2)} 秒
        </p>
        <video controls preload="metadata" src={url} ref={player} />
        <div className="row wrap">
          <label>
            检查位置（秒）{" "}
            <input
              type="number"
              min="0"
              max={target.duration}
              step=".1"
              value={point}
              onChange={(e) => setPoint(Number(e.target.value))}
            />
          </label>
          <Button
            variant="outline"
            onClick={() => run("抽帧", () => inspect(point))}
          >
            定位并查看前后 0.5 秒
          </Button>
          {state.seams.map((t: number) => (
            <Button
              variant="outline"
              key={t}
              onClick={() => run("抽帧", () => inspect(t))}
            >
              接头 {t.toFixed(2)} 秒
            </Button>
          ))}
        </div>
        {frames.length > 0 && (
          <div className="qc-frames">
            {frames.map((f) => (
              <figure key={f.seconds}>
                <img src={f.url} alt={f.seconds.toFixed(2) + " 秒画面"} />
                <figcaption>{f.seconds.toFixed(2)} 秒</figcaption>
              </figure>
            ))}
          </div>
        )}
        {versions.map((v: any) => (
          <Button
            variant="ghost"
            key={v.id}
            disabled={dirty}
            onClick={() => openVersion(v.id)}
          >
            播放与复核 · {v.label || "父版本"}
          </Button>
        ))}
      </section>
      <section>
        <h3>阿里云 ASR 台词核对</h3>
        <p>
          {target.has_audio === false && <strong>原片缺少音轨，可继续复核画面与接头。 </strong>}
          识别会上传当前视频音轨并消耗阿里云额度，同一音轨优先复用缓存。
          {target.duration > 180 &&
            `本片将分 ${Math.ceil(target.duration / 180)} 段识别。`}
          ASR 仅作文本线索，不替代人工听感与口型核对。
        </p>
        <Button
          variant="outline"
          disabled={dirty || target.has_audio === false}
          onClick={() =>
            run("识别台词", async () =>
              setRecord(await api("qc_transcribe", targetId)),
            )
          }
        >
          识别当前原片并核对台词
        </Button>
        {record.asr && (
          <>
            <p>
              <strong>真实转写{record.asr.cached ? "（缓存）" : ""}</strong>　
              {record.asr.text}
            </p>
            <p>
              逐字差异 <del>选定台词中缺失的字</del>　<ins>识别多出的字</ins>
            </p>
            <div aria-label="逐字差异">
              {record.diff?.map((d: any, i: number) =>
                d.op === "equal" ? (
                  <span key={i}>{d.actual}</span>
                ) : (
                  <span key={i}>
                    {d.expected && <del>{d.expected}</del>}
                    {d.actual && <ins>{d.actual}</ins>}
                  </span>
                ),
              )}
            </div>
            {dirty && <small>差异基于上次保存的台词。</small>}
          </>
        )}
      </section>
      <section>
        <h3>逐句复核台账</h3>
        {record.ai_triage && <p className="notice">AI 预审 · {record.ai_triage.visual_model && record.ai_triage.visual_model + " · "}{record.ai_triage.reason}
          {record.ai_triage.character_accuracy != null && ` · 字符准确率 ${(record.ai_triage.character_accuracy*100).toFixed(1)}%`}
          {record.ai_triage.review_seconds?.length > 0 && ` · 重点复核 ${record.ai_triage.review_seconds.join("、")} 秒`}
          {!record.ai_triage.visual_checked && " · 仅转写与媒体检查"}</p>}
        {state.triage_contact_url && <details><summary>查看预审关键帧与接头联系表</summary>
          <img src={state.triage_contact_url} alt="标有原片秒数的预审联系表"/></details>}
        <div className="row wrap">
          <label className="field">
            关联制作单
            <select
              className="select"
              disabled={!!target.scene_sheet_id}
              value={record.scene_sheet_id || ""}
              onChange={(e) => update({ scene_sheet_id: e.target.value })}
            >
              <option value="">手工填写</option>
              {state.sheets.map((s: any) => (
                <option key={s.id} value={s.id}>
                  {s.name}
                </option>
              ))}
            </select>
          </label>
          <Button
            variant="outline"
            disabled={!record.scene_sheet_id || record.lines.length > 0}
            onClick={() =>
              run("读取分镜", async () =>
                update({
                  lines: await api(
                    "qc_initialize_lines",
                    targetId,
                    record.scene_sheet_id,
                  ),
                }),
              )
            }
          >
            按制作单初始化空台账
          </Button>
        </div>
        {record.lines.map((r: any, i: number) => (
          <article className="qc-line" key={r.id}>
            <div className="row between">
              <strong>
                第 {i + 1} 句 · {Number(r.start).toFixed(1)}–
                {Number(r.end).toFixed(1)} 秒
              </strong>
              <Button
                size="sm"
                variant="ghost"
                onClick={() => run("抽帧", () => inspect(Number(r.start)))}
              >
                定位 / 抽帧
              </Button>
            </div>
            <div className="qc-fields">
              {[
                ["start", "开始（秒）"],
                ["end", "结束（秒）"],
              ].map(([k, label]) => (
                <label className="field" key={k}>
                  {label}
                  <Input
                    type="number"
                    step=".01"
                    min="0"
                    max={target.duration}
                    value={r[k]}
                    onChange={(e) =>
                      editLine(r.id, {
                        [k]:
                          e.target.value === "" ? "" : Number(e.target.value),
                      })
                    }
                  />
                </label>
              ))}
              {[
                ["expected_speaker", "应说人"],
                ["actual_speaker", "实际开口人"],
                ["heard_voice", "实听音色"],
                ["expected_text", "选定台词"],
                ["reason", "原因备注"],
              ].map(([k, label]) => (
                <label className="field" key={k}>
                  {label}
                  <Input
                    value={r[k]}
                    onChange={(e) => editLine(r.id, { [k]: e.target.value })}
                  />
                </label>
              ))}
              <Choice
                label="口型"
                value={r.lip_sync}
                values={lip}
                change={(v: string) => editLine(r.id, { lip_sync: v })}
              />
              <Choice
                label="逐句结论"
                value={r.status}
                values={verdict}
                change={(v: string) => editLine(r.id, { status: v })}
              />
            </div>
          </article>
        ))}
        <Button
          variant="outline"
          onClick={() => {
            const start = Math.min(
              Number(record.lines.at(-1)?.end || 0),
              Math.max(0, target.duration - 1),
            );
            update({
              lines: [
                ...record.lines,
                {
                  id: crypto.getRandomValues(new Uint32Array(4)).join("-"),
                  start,
                  end: Math.min(start + 1, target.duration),
                  expected_speaker: "",
                  expected_text: "",
                  actual_speaker: "",
                  heard_voice: "",
                  reason: "",
                  lip_sync: "ok",
                  status: "attention",
                },
              ],
            });
          }}
        >
          新增一句
        </Button>
        <div className="qc-fields">
          {Object.entries(dimensions).map(([k, label]) => (
            <Choice
              key={k}
              label={label}
              value={record[k]}
              values={summary}
              change={(v: string) => update({ [k]: v })}
            />
          ))}
          <Choice
            label="整体质检"
            value={record.status}
            values={{
              pending: "待复核",
              approved: "已通过",
              needs_work: "需处理",
            }}
            change={(v: string) => update({ status: v })}
          />
        </div>
        <Button
          disabled={!dirty}
          onClick={() =>
            run("保存台账", async () => {
              setRecord(await api("qc_save", targetId, record));
              setDirty(false);
              setMessage("逐句记录与质检结论已保存");
            })
          }
        >
          保存质检台账
        </Button>
      </section>
      <section>
        <h3>局部修音与交付</h3>
        {repairs.length > 0 && <div className="qc-line" aria-label="多句批量修音">
          <h4>批量修音</h4>
          <div className="row wrap">
            <Button variant="outline" onClick={()=>setChecked(repairs.map((r:any)=>r.id))}>全选需修音句</Button>
            {[...new Set<string>(repairs.map((r:any)=>r.expected_speaker).filter(Boolean))].map(s=>
              <Button key={s} variant="ghost" onClick={()=>setChecked(repairs.filter((r:any)=>r.expected_speaker===s).map((r:any)=>r.id))}>全选{s} {repairs.filter((r:any)=>r.expected_speaker===s).length} 句</Button>)}
          </div>
          {repairs.map((r:any)=><label key={r.id} className="check-label">
            <input type="checkbox" checked={checked.includes(r.id)} onChange={e=>setChecked(e.target.checked?[...checked,r.id]:checked.filter(id=>id!==r.id))}/>
            {r.start}–{r.end} 秒 · {r.expected_speaker} · {r.expected_text}</label>)}
          <Choice label="本批参考音" value={batchRef} change={setBatchRef} values={{
            auto:record.scene_sheet_id?"按说话人匹配 A/B 音色":"沿用下方干净参考窗",window:"统一干净参考窗",
            ...(record.scene_sheet_id?{a_audio:"统一制作单 A 音色",b_audio:"统一制作单 B 音色"}:{})}}/>
          {batchRef==="window" && refKind!=="window" && <div className="row">
            <label>本批参考开始（秒）<Input type="number" value={refStart} onChange={e=>setRefStart(e.target.value)}/></label>
            <label>本批参考结束（秒）<Input type="number" value={refEnd} onChange={e=>setRefEnd(e.target.value)}/></label></div>}
          <small>本批使用下方的模型、语速和情绪设置。{batchItems.some((i:any)=>i.ref_source.slot==="") && "有说话人未匹配，请选择统一参考音。"}</small>
          <Button variant="outline" disabled={dirty || target.has_audio === false || !selected.length || selected.length>20 || batchItems.some((i:any)=>i.ref_source.slot==="")} onClick={()=>run("查询本批报价",async()=>{
            setBatchQuote({...await api("repair_audio_batch_quote",targetId,batchItems), signature:batchSignature});
          })}>查询本批修音总报价</Button>
          {validBatch && <div>{batchQuote.items.map((i:any)=><p key={i.start}>{i.start}–{i.end} 秒 · {i.text} · {i.credits} 积分</p>)}
            <strong>共 {batchQuote.items.length} 句，合计 {batchQuote.total_credits} 积分</strong>
            <Button onClick={()=>run("正在生成并合成本批修音",()=>applyBatch(batchQuote))}>确认 {batchQuote.total_credits} 积分并一键链式修音</Button></div>}
        </div>}
        {state.pending_batches?.map((q:any)=><Button key={q.batch_quote_id} disabled={dirty} onClick={()=>run("继续本批修音",()=>applyBatch(q))}>
          继续已确认的批量修音 · 已完成 {q.done}/{q.total} 句 · 本批 {q.total_credits} 积分</Button>)}
        {line ? (
          <div className="qc-line">
            <label className="field">
              需修音的句子
              <select
                className="select"
                value={line.id}
                onChange={(e) => {
                  setQuote(null);
                  setLineId(e.target.value);
                }}
              >
                {repairs.map((r: any) => (
                  <option key={r.id} value={r.id}>
                    {r.start}–{r.end} 秒 · {r.expected_text}
                  </option>
                ))}
              </select>
            </label>
            <div className="qc-fields">
              <Choice
                label="克隆参考音"
                value={refKind}
                values={{
                  window: "当前视频的干净时间窗",
                  ...(record.scene_sheet_id
                    ? { a_audio: "制作单 A 音色", b_audio: "制作单 B 音色" }
                    : {}),
                }}
                change={(v: string) => {
                  setRefKind(v);
                  setQuote(null);
                }}
              />
              {refKind === "window" && (
                <>
                  <label className="field">
                    参考开始（秒）
                    <Input
                      type="number"
                      step=".1"
                      value={refStart}
                      onChange={(e) => {
                        setRefStart(e.target.value);
                        setQuote(null);
                      }}
                    />
                  </label>
                  <label className="field">
                    参考结束（秒）
                    <Input
                      type="number"
                      step=".1"
                      value={refEnd}
                      onChange={(e) => {
                        setRefEnd(e.target.value);
                        setQuote(null);
                      }}
                    />
                  </label>
                </>
              )}
              <Choice label="修音模型" value={model}
                values={{indextts2: "indextts2", "indextts2.5": "indextts2.5"}}
                change={(v: string) => { setModel(v); setQuote(null); }} />
              <label className="field">
                原生语速
                <Input type="number" min="0.5" max="2" step="0.05" value={speed}
                  onChange={(e) => { setSpeed(e.target.value); setQuote(null); }} />
              </label>
              <label className="field">
                情绪（选填）
                <Input
                  aria-describedby="emotion-help"
                  value={emotion}
                  onChange={(e) => {
                    setEmotion(e.target.value);
                    setQuote(null);
                  }}
                />
              </label>
              <small id="emotion-help">留空可最大限度保留原参考音色；填写情绪描述会改变声线</small>
            </div>
            <Button
              variant="outline"
              disabled={dirty || target.has_audio === false || !(Number(speed) >= 0.5 && Number(speed) <= 2)}
              onClick={() =>
                run("查询报价", async () =>
                  setQuote(
                    await api(
                      "repair_audio_quote",
                      targetId,
                      line.start,
                      line.end,
                      line.expected_text,
                      refKind === "window"
                        ? {
                            kind: "window",
                            ref_start: Number(refStart),
                            ref_end: Number(refEnd),
                          }
                        : { kind: "sheet", slot: refKind },
                      emotion,
                      model,
                      Number(speed),
                    ),
                  ),
                )
              }
            >
              查询精确 IndexTTS 报价
            </Button>
            {quote && (
              <p>
                <strong>本句报价 {quote.credits} 积分</strong>　
                <Button
                  onClick={() => run("生成并替换本句", () => apply(quote))}
                >
                  确认 {quote.credits} 积分并执行修音
                </Button>
              </p>
            )}
          </div>
        ) : (
          <p>将异常句标记为“局部修音”并保存，即可为该句查询报价。</p>
        )}
        {state.pending_repairs.map((q: any) => (
          <Button
            key={q.quote_id}
            variant="outline"
            onClick={() => run("继续原修音任务", () => apply(q))}
          >
            继续已确认任务 · {q.start}–{q.end} 秒「{q.text}」· {q.credits} 积分
          </Button>
        ))}
        {created && (
          <div className="qc-line">
            <strong>{created.label} · 与上方父版本对比</strong>
            {compareUrl && (
              <video controls preload="metadata" src={compareUrl} />
            )}
            <Button
              variant="outline"
              disabled={dirty}
              onClick={() => openVersion(created.id)}
            >
              打开新版本复核
            </Button>
          </div>
        )}
        {record.status === "approved" && !dirty ? (
          <>
            <h4>先超清，再加字幕</h4>
            <div className="row wrap">
              <Button
                variant="outline"
                onClick={() =>
                  run("打开原片目录", () => api("workbench_reveal", targetId, true))
                }
              >
                ① 打开原片去 Wink 超清
              </Button>
              <Button
                variant="outline"
                onClick={() =>
                  run("校验高清版", async () =>
                    showNew(await api("qc_import_upscaled", targetId)),
                  )
                }
              >
                ② 回填高清版
              </Button>
              <Button disabled={target.has_audio === false} onClick={() => {addToPost(high?.id || targetId,false);setMessage("已加入后期清单");}}>加入后期清单（累加不覆盖）</Button>
              {!high && target.kind !== "upscale" && <span className="notice">当前尚未回填超清版，直接加入将送原片；建议先走 Wink 超清再进后期</span>}
              <Button disabled={target.has_audio === false} onClick={() => addToPost(high?.id || targetId,true)}>立即前往后期</Button>
            </div>
          </>
        ) : (
          <p className="notice" role="status">
            {record.status === "approved" ? "请先保存质检更改" : "请先将上方整体质检设为「已通过」并保存"}，即可加入后期清单或立即前往后期。
            {target.has_audio !== false && "也可在原片库点击「送后期」直接预选此条。"}
          </p>
        )}
        <p className="muted">单条超清可在质检通过后打开原片去 Wink，再回填高清版。批量处理请在原片库勾选视频并导出待超清包，保留文件名前八位编号，完成后选择 Wink 输出文件夹回填。</p>
      </section>
      {(busy || message || dirty) && (
        <p role="status" className="qc-feedback">
          {busy ? busy + "…" : message || "更改待保存"}
        </p>
      )}
    </fieldset>
  );
}
