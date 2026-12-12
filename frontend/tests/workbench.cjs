const { chromium } = require("playwright");
const fs = require("node:fs");
const path = require("node:path");
const assert = require("node:assert/strict");
(async () => {
  const assets = path.resolve(__dirname, '../../dialogue_tool/ui/app');
  const validation = path.resolve(__dirname, '../../validation');
  fs.mkdirSync(validation, {recursive:true});
  const script = fs.readFileSync(path.join(assets, 'workbench.js'), 'utf8').replaceAll('</script', '<\\/script');
  fs.writeFileSync(path.join(validation, 'workbench.html'), '<!doctype html><html lang="zh-CN"><meta charset="UTF-8"><style>'+fs.readFileSync(path.join(assets,'workbench.css'),'utf8')+'</style><div id="root"></div><script type="module">'+script+'</script></html>');
  const browser = await chromium.launch({ ...(process.platform === "win32" ? {channel: "msedge"} : {}), headless: true });
  const page = await browser.newPage({
    viewport: { width: 1560, height: 920 },
  });
  const errors = [];
  page.on("pageerror", (e) => {
    errors.push(e.message);
    console.log("PAGE ERROR", e.message);
  });
  global.testPage = page;
  const initializeBackend = () => {
    const p = {
      id: "p1",
      name: "插翅难逃第2集 · 验证项目",
      groups: [
        {
          id: "g1",
          frame_a: 1,
          frame_b: 2,
          selected: true,
          needs_review: false,
          person_a: "豪哥，深色外套",
          person_b: "聆听者",
          generation_bindings: { voice_name: "豪哥参考音色" },
        },
      ],
      scan: {
        frames: [
          { id: 1, seconds: 1 },
          { id: 2, seconds: 2 },
        ],
      },
      generation: {
        model: "MiniMax-H3",
        global_prompt: "完整台词必须保留",
        duration: 15,
        ratio: "4:3",
        resolution: "768P",
        provider: "compshare",
        use_context_ir: true,
        prompt_mode: "shared",
        tasks: {},
      },
    };
    const items = [
      {
        id: "gen1",
        kind: "generation",
        project_id: "p1",
        project_name: p.name,
        group_id: "g1",
        group_number: 1,
        status: "downloaded",
        archive_path: "archive1",
        available: true,
        model: "MiniMax-H3",
        duration: 15,
        context_ir: true,
      },
      {
        id: "post1", output_sha256:"file-hash",
        kind: "post",
        project_id: "p1",
        project_name: p.name,
        group_id: "g1",
        group_number: 1,
        status: "complete",
        source_path: "archive1",
        path: "final.mp4",
        available: true,
        captions: true,
        profile: "local-spatial-v1",
        review_note: "请核对实际对白与字幕",
        accepted: false,
      },
    ];
    const publication = {status:"published",slot:"01",account:"已核验账号",published_at:1700000000,cleanup_status:"deleted"};
    window.__project = p;
    window.__calls = [];
    window.__messages = [{id: "remember", role: "user", text: "之前确认的台词与音色", project_name: p.name}];
    window.pywebview = {
      api: new Proxy(
        {},
        {
          get:
            (_, name) =>
            async (...args) => {
              window.__calls.push([name, ...args]);
              if (name === "wan_save_key" || name === "wan_key_status") return {valid:true, source:"万相专用文件"};
              if (name === "qc_batch_export_for_upscale") return {count:args[0].length, directory:"Wink 输入"};
              if (name === "qc_batch_import_upscaled_dir") return {success:1, failed:1, skipped:1, unmatched:1, rows:[
                {status:"success", filename:"abc12345__成片_超清.mp4", item_id:"latest-raw", message:"1480×1108"},
                {status:"failed", filename:"bad.mp4", message:"时长偏差超过 0.5 秒"},
                {status:"skipped", filename:"old.mp4", message:"已回填"},
                {status:"unmatched", filename:"other.mp4", message:"未匹配到导出记录"}]};
              if (name === "qc_import_external") {
                const external = {id:"qc-external",kind:"external",project_id:"external-test",project_name:"第四课试片",
                  label:"外部原片",status:"downloaded",available:true,duration:6,resolution:"96×64"};
                items.push(external);
                return external;
              }
              if (name === "qc_state") return {target:items.find(v => v.id === args[0]), sheets:window.__sceneSheets || [], seams:[3],
                providers:[], pending_repairs:[], record:window.__qcRecord || {target_id:args[0],status:"pending", revision:0,
                  lines:[],voice_conclusion:"pending",lines_conclusion:"pending",lips_conclusion:"pending",splice_conclusion:"pending"}};
              if (name === "qc_save") return window.__qcRecord = {...args[1], revision:args[1].revision+1};
              if (name === "qc_transcribe") return window.__qcRecord = {...window.__qcRecord, asr:{text:"听我说"},
                diff:[{op:"replace", expected:"他", actual:"我"}]};
              if (name === "qc_extract_frames") return args[1].map(seconds => ({seconds,url:"about:blank"}));
              if (name === "qc_batch_triage_status") return window.__triageState || null;
              if (name === "qc_batch_triage_preview") return {run_id:'review-only',run_asr:args[1],run_visual:args[2],
                total:args[0].length,uncached_count:1,call_count:1,items:args[0].map(id=>({id}))};
              if (name === "qc_batch_triage_start") return window.__triageState={run_id:args[3],done:1,total:1,status:'complete',results:[]};
              if (name === "repair_audio_batch_quote") return {batch_quote_id:'batch-qc',total_credits:.6,items:args[1].map(s=>({...s,credits:.3}))};
              if (name === "repair_audio_batch_apply") {
                const item={...items.find(i=>i.id==='qc-external'),id:'batch-repair',kind:'repair',parent_id:'qc-external',label:'合并修音'};
                items.push(item); return item;
              }
              if (name === "repair_audio_quote") return {quote_id:"qc-quote",credits:0.3};
              if (name === "repair_audio_apply" || name === "qc_import_upscaled") {
                const repair = name === "repair_audio_apply";
                const version = {...items.find(v => v.id === "qc-external"), parent_id:"qc-external",
                  id:repair?"qc-repair":"qc-upscale", kind:repair?"repair":"upscale", label:repair?"外部原片 · 局部修音":"外部原片 · 超清"};
                items.push(version);
                return version;
              }
              if(name === "scene_state") return {sheets:window.__sceneSheets || [], assets:window.__sceneAssets || [], timings:window.__timings || {}};
              if(name === "scene_verify_asset") {
                window.__sceneAssets = (window.__sceneAssets || []).map(a => a.asset_id === args[0] ? {...a,verified:true} : a);
                return args[0];
              }
              if(name === "scene_archive") {
                const sheet = window.__sceneSheets.find(s => s.id === args[0]);
                const updated = {...sheet, archived: args[1]};
                window.__sceneSheets = window.__sceneSheets.map(s => s === sheet ? updated : s);
                return updated;
              }
              if(name === "scene_import_batch_file") {
                const rows = ['甲','乙'].map((n,i)=>({...window.__sceneSheets[0],id:'batch-'+i,revision:1,
                  batch_name:'换装茶楼',name:'茶楼'+n,channel:i?'wan':'compshare'}));
                rows[0].asset_reviews={};
                window.__sceneSheets.push(...rows);
                return {count:2,items:rows.map(s=>({id:s.id,name:s.name,missing_slots:['scene_image'],warnings:[]}))};
              }
              if(name === "scene_apply_asset_batch") {
                for(const s of window.__sceneSheets.filter(s=>args[0].includes(s.id))) {
                  s.assets={...s.assets,[args[1]]:args[2]}; s.revision++;
                }
                return {count:args[0].length};
              }
              if(name === "scene_duplicate") {
                const s=window.__sceneSheets.find(s=>s.id===args[0]);
                const copy={...s,id:'copy',name:s.name+'（副本）',revision:1};
                window.__sceneSheets.push(copy); return copy;
              }
              if(name === "scene_delete") {
                window.__sceneSheets=window.__sceneSheets.filter(s=>s.id!==args[0]); return true;
              }
              if(name === "scene_enqueue_batch") {
                const creation_id='scene-merged';
                if(!window.__batchRetried){window.__batchRetried=true;throw Error('模拟桥接中断');}
                for(const item of args[0]) {
                  const s=window.__sceneSheets.find(s=>s.id===item.sheet_id);
                  const wan=s.channel==='wan';
                  window.__videoJobs.push({id:'job-'+s.id,batch_id:s.id,creation_id,scene_sheet_id:s.id,
                    source_project_name:s.name,model:wan?'wan3.0-video':'MiniMax-H3',group_number:1,part:1,part_count:1,
                    prompt:s.name,phase:'awaiting_approval',references:[],card:{id:'card-'+s.id,provider:s.channel,
                      ceiling:wan?840:70,available_credits:100,sufficient:true}});
                }
                return {creation_id,failed:[]};
              }
              if(name === "scene_image_prompts") return {a:"主角三视图",b:"配角三视图",scene:"无人空镜"};
              if(name === "scene_choose_asset") {
                const key = args[0];
                const asset = {asset_id:key, kind:key.endsWith("audio")?"audio":"image", name:key};
                if (!(window.__sceneAssets ||= []).some(a => a.asset_id === key)) window.__sceneAssets.push(asset);
                return asset;
              }
              if(name === "scene_preview") return "about:blank";
              if(name === "scene_batch_preview") return args[0].map(s=>s.channel === "wan"
                ? {total_fee_fen:840,warnings:[]} : {total_credits:70,warnings:[]});
              if(name === "scene_propose" && args[1]==="director") return {result:{
                director:{scene_prompt:"茶室窗边空镜"},a_look:"灰衣",b_look:"蓝衣",warnings:[],
                shots:[{speaker:"A",focus:"A",text:"来了吗？",seconds:3,action:"放下杯子"}]
              }};
              if(name === "scene_propose" && args[1]==="review") return {result:{
                dialogue:"逐镜复核",camera:"检查轴线",continuity:"检查茶杯",timing:"尾拍"
              }};
              if(name === "scene_generate_asset") return {asset_id:"draft-pic",kind:"image",name:"空镜图",verified:false};
              if(name === "scene_propose") return {result:{
                direct:{copy:"口播甲",selected:"A：来了吗？\nB：来了。"},
                question:{copy:"口播乙",selected:"B：谁来了？\nA：是我。"}
              }};
              if(name === "scene_queue_preview") {
                if(args[1].channel !== "wan") return {total_credits:70,warnings:[],segments:[{
                  duration:13,estimated_credits:70,bound_prompt:"<Picture 1> <Picture 2> <Picture 3> <Audio 1>",references:[]
                }]};
                return {provider:"wan",currency:"CNY",total_fee_fen:840,warnings:[],segments:[{
                  duration:28,estimated_fee_fen:840,bound_prompt:"图片1 图片2 图片3 音频1 音频2",references:[]
                }]};
              }
              if(name === "scene_enqueue") {
                if(args[1].channel !== "wan") return {batch_id:"scene-test",job_ids:["job-1"]};
                const references = ["图片1","图片2","图片3","音频1","音频2"].map((token,i)=>({
                  type:i<3?"image":"audio",role:["男主","聆听者","场景","音色","配角音色"][i],token,url:"about:blank"}));
                window.__videoJobs.push({id:"scene-wan",batch_id:"scene-wan-batch",source_project_name:window.__sceneSheets[0].name,
                  scene_sheet_id:args[0],model:"wan3.0-video",part:1,part_count:1,duration:28,ratio:"4:3",resolution:"480P",
                  prompt:"图片1 图片2 图片3 音频1 音频2",references,phase:"awaiting_approval",
                  card:{id:"scene-card",provider:"wan",currency:"CNY",ceiling:840}});
                return {batch_id:"scene-wan-batch",job_ids:["scene-wan"]};
              }
              if(name === "scene_save") {
                const saved={...args[0], id:"test-scene", revision:args[0].revision+1};
                window.__sceneSheets=[saved];
                return saved;
              }
              if(name === "scene_plan") {
                const shots=args[0].shots;
                if(!shots.length || shots.some(s=>!s.text.trim()))throw Error("请填写镜头台词");
                return [{seconds:3,shots:shots.map((s,i)=>({...s,number:i+1}))}];
              }
              if (window.__failApi?.[name]) throw new Error(window.__failApi[name]);
              if(name==='workbench_tasks' && window.__tasksOverride)return {items:window.__tasksOverride};
              if (name === "workbench_tasks") return {items:[
                {id:'history-complete',project_id:'p1',project_name:'历史第一集',group_number:1,round:0,segment:{index:1,count:2},model:'MiniMax-H3',provider:'compshare',provider_label:'优云智算 H3',duration:15,ratio:'16:9',resolution:'768P',status:'downloaded',status_label:'已完成',category:'completed',submit_id:'history-id',task_id:'platform-old',created_at:1794748500,prompt:'历史提交的提示词',references:[],available:true,submitted:true},
                {id:'current-running',project_id:'other',project_name:'另一集',group_number:2,model:'seedance_2.5',provider:'dreamina',provider_label:'即梦',duration:15,status:'running',status_label:'生成中',category:'running',submit_id:'running-id',created_at:1794748600,prompt:'正在处理的提示词',references:[],available:false,submitted:true},
                {id:'current-attention',project_id:'p1',project_name:'当前第一集',group_number:1,segment:{index:2,count:2},model:'MiniMax-H3',provider:'compshare',provider_label:'优云智算 H3',duration:15,status:'completed',status_label:'已生成 · 下载待处理',category:'attention',submit_id:'download-id',created_at:1794748700,prompt:'下载待处理的提交原文',error:'下载连接失败',references:[],available:false,submitted:true},
                {id:'history-failed',project_id:'p1',project_name:'历史第一集',group_number:3,model:'MiniMax-H3',provider:'compshare',provider_label:'优云智算 H3',duration:15,status:'failed',status_label:'失败',category:'failed',submit_id:'failed-id',created_at:1794748400,prompt:'失败任务原文',error:'平台失败',references:[],available:false,submitted:true}
              ]};
              if (name === "workbench_media") return {url:'data:video/mp4;base64,',path:'test-video.mp4'};
              if (name === "workbench_legacy_resume") return {message:'此旧轮次查询结束，可用视频已保存，失败项请查看任务记录'};
              if(name==='workbench_video_check')return window.__checkResult || {ready:true,missing:[],errors:[]};
              if(name==='workbench_video_check_status')return {busy:false,phase:'检查完成'};
              if(name==='workbench_video_voice')return {url:'data:audio/mp3;base64,'};
              if(name==='workbench_video_draft'){const jobs=window.__videoJobs.filter(j=>j.batch_id===args[0]);jobs.forEach(j=>{j.phase='canceled';j.card=null;});if(jobs[0].model==='wan3.0-video')return {scope:[],config:jobs[0].requested_config,voice_source:null};return {scope:[{project_id:jobs[0].source_project_id,group_id:jobs[0].source_group_id}],config:jobs[0].requested_config,voice_source:'baseline'};}
              if (name === "workbench_video_sources") return [{id:'p1',name:'素材项目',groups:[{id:'g1',number:1,selected:true}]},{id:'other',name:'另一集',groups:[{id:'g1',number:1,selected:true}]}];
              if (name === "workbench_video_preset") return {model:'MiniMax-H3',duration:15,ratio:'16:9',resolution:'768P',prompt_mode:'shared',common_prompt:'原镜头，台词：“原台词”，原声音。',baseline_id:'h3-first-v1',auto_split_dialogue:true,use_context_ir:true,preserve_prompt:true,audio_first:false};
              if (name === "workbench_video_models") return [{model:'seedance_2.5',label:'即梦 2.5',min:4,max:30,ratios:['16:9','4:3'],resolutions:['720p','1080p','4k']}];
              if (name === 'workbench_wan_prepare') {
                const [config, id] = args;
                (window.__videoJobs ||= []).push({...config, id, batch_id:id, requested_config:config, source_project_name:'万相文生视频',
                  part:1, part_count:1, prompt:config.common_prompt, phase:'awaiting_approval',
                  card:{id:'wan-card', provider:'wan', currency:'CNY', ceiling:150}});
                return {batch_id:id, job_ids:[id]};
              }
              if (name === "workbench_video_jobs") return window.__videoJobs || [];
              if (name === "workbench_video_create_batch") {
                if(window.__holdCreation)await new Promise(resolve=>{window.__releaseCreation=resolve;});
                const scope=args[0],config=args[1],requestId=args[3];
                window.__batchReceipts ||= {};
                if(window.__batchReceipts[requestId])return window.__batchReceipts[requestId];
                const result={items:[]};
                for(const source of scope){
                if(window.__failGroup===source.project_id){result.items.push({...source,status:'failed',message:'测试单组失败'});continue;}
                const args=[source.project_id,[source.group_id],config];
                const n=(window.__videoJobs || []).length+1;
                (window.__videoJobs ||= []).push({id:'job'+n,batch_id:'batch'+n,creation_id:requestId,source_project_id:source.project_id,source_group_id:source.group_id,requested_config:config,source_project_name:'素材项目',group_number:1,part:1,part_count:1,model:args[2].model,duration:15,ratio:'16:9',resolution:args[2].resolution,phase:'awaiting_approval',references:[],prompt:args[2].common_prompt,card:{id:'card'+n,ceiling:155,available_credits:9999,sufficient:true,provider:'compshare',use_context_ir:true}});
                result.items.push({...source,status:'created',job_ids:['job'+n],batch_id:'batch'+n});
                }
                window.__batchReceipts[requestId]=result;return result;
              }
              if(name==='workbench_video_approve_batch'){return args[0].map(c=>{window.__videoJobs.find(j=>j.id===c.job_id).phase='submitting';window.__videoJobs.find(j=>j.id===c.job_id).submit_id='submitted-'+c.job_id;return {id:c.job_id,ok:true};});}
              if (name === "workbench_video_approve") {window.__videoJobs.find(j=>j.id===args[0]).phase='submitting'; return true;}
              if (name === "select_project") { p.id = args[0]; p.name = "另一个项目"; p.groups = []; return true; }
              if (name === "agent_stop") { window.__agentBusy = false; return true; }
              if (name === "choose_video") {
                p.id = "imported"; p.name = "刚导入的视频"; p.groups = []; p.scan = null;
                window.__imported = true;
                return true;
              }
              if (name === "workbench_legacy_nav") {
                if (args.length) window.__legacyNav = args[0];
                return !!window.__legacyNav;
              }
              if (name === "get_state")
                return {
                  project: p,
                  projects: [p, {id: "other", name: "另一个项目"}],
                  busy: !!window.__agentBusy,
                  navigation_busy: false,
                  version: JSON.stringify(p),
                  message: "准备就绪",
                };
              if(name==='workbench_group_batch'){return args[0].map(v=>{window.__trashGroups ||= {}; window.__trashGroups[v.project_id+':'+v.group_id]=args[1]==='trash';return {...v,ok:true};});}
              if(name==='workbench_media_batch')return args[0].map(id=>({id,ok:true}));
              if (name === "phone_distribution_state") return {
                phones: [{slot:"01",suffix:"000001",online:true},{slot:"02",suffix:"000002",online:true}],
                jobs: window.__publishedFixture ? [
                  {id:"published-queued",slot:"01",file:"published.mp4",phase:"queued",detail:"此前排队",publication},
                  {id:"published-missing",slot:"02",file:"published.mp4",phase:"missing",detail:"此前待复核",publication},
                ] : [],
                batches: window.__phoneBatches || [], error:"",
              };
              if (name === "douyin_default_hashtags") {
                if (args.length) window.__hashtags=args[0];
                return window.__hashtags || ["#常用"];
              }
              if (name === "douyin_publish_plan_defaults") {
                const plan = {title:"推荐标题",caption:"推荐正文",hashtags:["#推荐"],publish_mode:"public",schedule_at:""};
                return Array.isArray(args[0]) ? Object.fromEntries(args[0].map(id=>[id,plan])) : plan;
              }
              if (name.startsWith("publish_queue_")) {
                const q = window.__publishQueue ||= {"01":[], "02":[]};
                if (name === "publish_queue_add") for(const entry of args[0]) q[entry.slot].push({...entry,id:entry.media_id,file:entry.media_id+".mp4"});
                if (name === "publish_queue_remove") for (const s of ["01","02"]) q[s]=q[s].filter(e=>e.id!==args[0]);
                if (name === "publish_queue_reorder") q[args[0]]=args[1].map(id=>q[args[0]].find(e=>e.id===id));
                if (name === "publish_queue_plan_save") Object.values(q).flat().find(e=>e.id===args[0]).publish_plan=args[1];
                if (name === "publish_queue_dispatch_next") for(const s of args[0]) q[s].shift();
                return {slots:q,notices:[]};
              }
              if (name === "douyin_probe_screens") return [{slot:"01",online:true,ok:true,width:200,height:450,message:"截图正常"}];
              if (name === "douyin_publish_preview") return "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII=";
              if (name === "phone_distribution_start") {
                window.__phoneBatches = [{id:"batch1", created:1700000000, action:"分发", rows:[{slot:"02",suffix:"000002",file:"final.mp4",result:"skipped_record"}]}];
                return [{batch_id:"batch1"}];
              }
              if (name === "phone_distribution_resume") {
                if (args[0] === "pending-slot-02" && args[1] === false) {
                  window.__slot02Verified = true;
                  return {phase:"done", batch_id:"slot-02-verified"};
                }
                if (args[0] !== "published-missing" || args[1] !== false) throw new Error("已发布任务仅可复核");
                window.__phoneBatches.push({
                  id:"verify-existing", created:1700000001, action:"复核手机",
                  rows:[{slot:"02",suffix:"000002",file:"published.mp4",result:"missing",detail:"核查完成"}],
                });
                return {batch_id:"verify-existing"};
              }
              if (name === "douyin_review_capture")
                return {token:args[3] ? "work" : "profile",url:"data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII="};
              if (name === "douyin_review_confirm") {window.__checkOld = false; return true;}
              if (name === "douyin_publication_center") {
                const common = {slot:"02",file:"final.mp4",media_id:"post1",time:1700000000,hashtags:["#生活"],
                  account:"",duration:15,overlap:[],evidence:[],digest:"file-hash"};
                return {reviews:[], rows:[
                  {...common,status:"published",batch_id:"old",title:"",excerpt:"如果没有天赋，那就不断的重复",account:"旧账号"},
                  {...common,status:"uploaded",title:"新作",selection:"new"},
                  {...common,status:"uploaded",title:"早期分发作品",selection:"chosen",overlap:["draft_saved"]},
                ]};
              }
              if (name === "douyin_prepare_selected") {
                return window.__douyinBatch = {
                  id:"selected",mode:"prepare",status:"finished",created:1700000000,
                  rows:[{slot:"02",status:"ready",account:"测试账号",video:"chosen.mp4"}],
                  warnings:[{slot:"02",previous_slot:"01",account:"其他账号",title:"前作",reasons:["跨账号文案相同"]}],
                  warning_token:"checked"
                };
              }
              if (name === "douyin_publish_state") {
                return {
                  phones: [
                    {slot:"01",suffix:"000001",online:true,operation:window.__follow,published_count:2,ready_sha256:"same",has_target:true,distribution_batch_id:"first",
                      target_status:"ready",target_file:"第一条.mp4",target_note:"已传待发布"},
                    {slot:"02",suffix:"000002",online:true,published_count:3,has_target:!!window.__slot02Verified,distribution_batch_id:"second",
                      target_file:"第二条.mp4",...(window.__slot02Verified ? {target_status:"ready",target_note:"已传待发布"} :
                        {target_status:"verify",target_note:"待复核 USB",verify_job_id:"pending-slot-02"})},
                  ],
                  pending_reviews:window.__checkOld ? [{slot:"02",batch_id:"old",revision:"rev",account:"账号",title:"旧作品",submitted:1700000000}] : [],
                  batch: window.__douyinBatch || null,
                  error: "",
                };
              }
              if (name === "douyin_publish_start") {
                if (window.__holdPublishStart) await new Promise(resolve => { window.__releasePublishStart = resolve; });
                window.__douyinBatch = {
                  id: "douyin-preflight", mode: "prepare", status: "running", created: 1700000000,
                  rows: [{slot:"01",status:"ready",account:"测试账号",video:"IMG_0001.MOV"}, {slot:"02",status:"running"}],
                };
                return window.__douyinBatch;
              }
              if (name === "douyin_publish_confirm") {
                const batch = window.__douyinBatch;
                if (args.length !== 1 || args[0] !== batch?.id || batch.mode !== "prepare" || batch.status !== "finished") {
                  throw new Error("只能确认已完成的发布前检查");
                }
                batch.mode = "publish";
                batch.status = "running";
                batch.rows[0].status = "submission_unknown";
                return batch;
              }
              if (name === "douyin_auto_cleanup_state") {
                return {
                  phones: [{slot:"01",suffix:"000001",online:true}, {slot:"02",suffix:"000002",online:false}],
                  batch: window.__autoCleanupBatch || null,
                  recent_batches: [window.__autoCleanupBatch, window.__earlierCleanupBatch].filter(Boolean),
                  busy: window.__autoCleanupBatch?.status === "running",
                  error: "",
                };
              }
              if (name === "douyin_auto_cleanup_start") {
                if (args.length) throw new Error("自动清理依据已核验的发布记录");
                if (window.__holdCleanupStart) await new Promise(resolve => { window.__releaseCleanupStart = resolve; });
                window.__autoCleanupBatch = {
                  id: "published-cleanup-demo",
                  status: "running",
                  created: 1700000002,
                  rows: [
                    {slot:"01",status:"published",cleanup_status:"checking",cleanup_detail:"已找到发布记录，正在核对原片",album_filename:"IMG_0001.MOV",account:"测试账号"},
                    {slot:"02",status:"published",cleanup_status:"blocked",cleanup_detail:"手机离线，跳过本次操作",album_filename:"IMG_0012.MOV"},
                  ],
                };
                return window.__autoCleanupBatch;
              }
              if (name === "workbench_library")
                return {
                  items: window.__queueFixture ? [...items, ...Array.from({length:19}, (_,i) => ({
                    ...items[1], id:"queue-"+i, path:"queue-"+i+".mp4", group_number:i+2
                  }))] : window.__postRows ? [...items, ...window.__postRows] : window.__wanLibrary ? [...items, ...['wan-text','p1'].map((id,i)=>({
                    ...items[0], id:'wan-raw-'+i, model:'wan3.0-video', project_id:id,
                    project_name:'万相回归原片 '+i, context_ir:null, resolution:'480P', ratio:'adaptive',
                    archive_path:'', path:'wan-'+i+'.mp4', width:740, height:554, has_audio:i===0
                  }))] : window.__publishedFixture ? [...items, {...items[1],id:"published-post",group_number:2,path:"published.mp4",publication}]
                    : window.__overviewFixtures ? [...items.map(v => window.__assemblyFixture && v.kind === 'generation' ? {...v, project_id:'other', assembly_id:'assembly1'} : v), {id: "assembly1", kind: "assembly", project_id: "other", project_name: "另一集", label: "完整拼接", status: "downloaded", available: true, duration: 30, context_ir: false, parts: []}] : items,
                  groups: [{id: "p1:g1", project_id: "p1", project_name: "第一集", group_id: "g1", group_number: 1, person_a: "豪哥", generated: 1}, {id: "other:g1", project_id: "other", project_name: "另一集", group_id: "g1", group_number: 1, person_a: "黑衣男子", generated: 0}].map(g=>({...g,trashed:!!window.__trashGroups?.[g.id]})),
                  projects: [
                    { id: p.id, name: p.name, groups: p.groups.length, generated: 1 },
                    ...(window.__imported ? Array.from({length: 20}, (_, i) => ({id: `old${i}`, name: `历史项目${i}`, groups: 1, generated: 0})) : []),
                  ],
                  runs: window.__postRuns || [],
                  scene_projects:window.__rawProjects || [],
                  post_available: true,
                };
              if (name === "agent_state")
                return {
                  connected: !window.__disconnected,
                  model: 'gpt-6.3-astra',
                  effort: 'medium',
                  messages: window.__messages,
                  busy: !!window.__agentBusy,
                  active_project_id: window.__agentBusy ? "imported" : null,
                  active_project_name: window.__agentBusy ? "刚导入的视频" : null,
                  pending_approval: window.__approval || null,
                };
              if (name === "workbench_post_settings")
                return {
                  available: true,
                  profile: "local-spatial-v1",
                  bgm: "统一背景音乐.mp3",
                  output_root: "最终视频",
                };
              if (name === "agent_files")
                return { voices: [], attachments: [] };
              if (name === "get_image")
                return {
                  url:
                    "data:image/svg+xml," +
                    encodeURIComponent(
                      '<svg xmlns="http://www.w3.org/2000/svg" width="640" height="480"><rect width="640" height="480" fill="#e5ecf6"/></svg>',
                    ),
                  width: 640,
                  height: 480,
                };
              if (name === "workbench_apply_h3_baseline") {
                Object.assign(p.generation, {baseline_id: "h3-first-v1", dialogue_policy: 'dialogue-two-v1', global_prompt: '原镜头，台词：“原台词”，原声音。', preserve_prompt: true, ratio: "16:9", audio_first: false});
                return true;
              }
              if (name === "workbench_generation_preview") return {
                ready: true, errors: [], warnings: [], execution_sheets: [1, 2].map(index => ({
                  group_id: `g1__dialogue_part_${index}`, source_group_id: 'g1', segment: {index, count: 2},
                  baseline_name: "实测流程 · 自动分段", bound_prompt: `<Picture 1>第${index}段台词，<Picture 2>聆听，<Audio 1>音色`,
                  role_bindings: [
                    {token: "<Picture 1>", role: "男主", type: "image", side: "a", sha256: "a123", variant: "repaired", clean_reviewed: true, path: "A.png"},
                    {token: "<Picture 2>", role: "聆听者", type: "image", side: "b", sha256: "b456", variant: "original", clean_reviewed: true, path: "B.png"},
                    {token: "<Audio 1>", role: "音色", type: "audio", sha256: "c789", path: "voice.mp3"}
                  ]
                }))
              };
              if (["workbench_reference", "workbench_group_image", "workbench_history_reference"].includes(name)) return {url: "data:image/svg+xml," + encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" width="640" height="480"><rect width="640" height="480" fill="#e5ecf6"/></svg>')};
              if (name === "workbench_enter_generation") {
                if (Object.values(p.generation.tasks).every(t => ['downloaded', 'failed', 'canceled'].includes(t.status))) p.generation.tasks = {};
                return {ready: true};
              }
              if (name === "workbench_poster") {
                if (!window.__posterSize) return null;
                const canvas = document.createElement('canvas');
                [canvas.width, canvas.height] = window.__posterSize;
                return canvas.toDataURL();
              }
              if (name === "workbench_captions")
                return {
                  text: "1\n00:00:00,000 --> 00:00:01,000\n真实字幕\n",
                  revision: "rev1",
                };
              if (name === "workbench_test_asr") return {ok:true,route:"系统代理",elapsed:0.1};
              if (name === "workbench_check_srt") return {count:1,issues:[]};
              if (name === "workbench_retry_asr") return {id:"retry",status:"running"};
              if (name === "workbench_start_post")
                return { id: "run1", status: "running" };
              if (name === "workbench_review") {
                items.find((v) => v.id === args[0]).accepted = args[1];
                return true;
              }
              if (name === "workbench_prepare") {
                window.__approval = {
                  id: "confirmation1",
                  count: 2,
                  ceiling: 310,
                  available_credits: 500,
                  sufficient: true,
                  model: "MiniMax-H3",
                  duration: 15,
                  ratio: "4:3",
                  resolution: "768P",
                  use_context_ir: true,
                  character_previews: [],
                };
                return true;
              }
              if (name === "agent_approve") return true;
              if (name === "agent_models") { window.__disconnected = false; return [
                  {
                    model: "gpt-6.3-astra",
                    defaultReasoningEffort: "medium",
                    supportedReasoningEfforts: [{ reasoningEffort: "medium" }],
                  },
                ]; }
              if (['start_analysis','agent_send','agent_send_global'].includes(name)) return true;
              (window.__unexpectedCalls ||= []).push(name);
              throw new Error('Unmocked desktop API: ' + name);
            },
        },
      ),
    };
  };
  async function openLegacyGeneration() {
    const summary = page.getByText('旧版模式与独立文生视频（备用）',{exact:true});
    if (await summary.isVisible() && !(await summary.evaluate(el => el.parentElement.open))) await summary.click();
  }
  async function enterLegacyNavigation() {
    await page.getByRole('heading',{name:'双人场景制作',exact:true}).waitFor();
    assert.equal(await page.locator('.legacy-nav').count(), 0);
    await page.getByRole('button',{name:'设置',exact:true}).click();
    assert.equal(await page.locator('.settings-grid h2:visible').count(), 3);
    await page.getByText('旧版服务与历史工具（备用）',{exact:true}).click();
    await page.getByLabel('显示左侧「旧版剧集拆解」菜单').check();
    assert.ok(await page.getByRole('button',{name:'连接即梦'}).isVisible());
    assert.equal(await page.locator('.legacy-nav').getAttribute('open'), null);
    await page.getByRole('button',{name:'视频生成',exact:true}).click();
    await page.getByLabel('显示旧版剧集历史').check();
    await page.getByText('旧版剧集拆解（备用）',{exact:true}).click();
    await page.getByRole('button',{name:'图片组总览',exact:true}).click();
  }
  async function step4Regression() {
    await page.goto('about:blank');
    await page.evaluate(initializeBackend);
    await page.evaluate(() => {
      const assets = Array.from({length:11}, (_, i) => ({asset_id:'asset-'+i, kind:i<9?'image':'audio',
        name:'参考'+i+(i<9?'.png':'.wav'), verified:i!==8 && i!==9}));
      window.__sceneAssets = assets;
      window.__sceneSheets = Array.from({length:20},(_,i)=>({id:'card-'+i, revision:2, channel:'wan', name:'片名 '+i,
        batch_name:i<10?'茶楼':'书房', resolution:'480P',ratio:'4:3',limit:30,include_b_audio:true,setting:'茶楼',a_name:'甲',b_name:'乙',
        source_copy:i===0?{final:'新稿，AB！'}:{}, shots:[{text:'台词 '+i,seconds:2,speaker:'A',focus:'A',action:''}],
        assets:{a_image:'asset-'+(i%4),b_image:'asset-'+(4+i%4),
          scene_image:'asset-8',a_audio:'asset-9',b_audio:'asset-10'}}));
      window.__timings=Object.fromEntries(window.__sceneSheets.map(s=>[s.id,{seconds:2,segments:1}]));
      window.__rawProjects=[{id:'scene-card-0',name:'片名 0',batch_name:'茶楼',archived:true}];
      const media={project_id:'p1',project_name:'双人测试片',group_number:3,available:true,qc_scene_sheet_id:'card-0'};
      window.__postRows=[{...media,id:'scene-raw',kind:'generation',status:'downloaded',archive_path:'main-raw.mp4'},
        {...media,id:'scene-final',kind:'post',status:'complete',path:'main.mp4',source_path:'main-raw.mp4'},
        {id:'old-part',project_id:'p1',kind:'generation',assembly_id:'joined',status:'downloaded',available:true},
        {id:'old-failed',project_id:'p1',kind:'generation',status:'failed',available:false},
        {id:'old-post-failed',project_id:'p1',kind:'post',status:'failed',available:false}];
      const task={category:'draft',phase:'awaiting_approval',references:[],part:1,part_count:1};
      window.__tasksOverride=[{...task,id:'task-main',project_id:'scene-card-0',project_name:'新任务',provider:'wan',batch_id:'main-batch'},
        {...task,id:'task-old',project_id:'p1',project_name:'旧任务',provider:'dreamina',batch_id:'old-batch'}];
      window.__videoJobs=window.__tasksOverride.flatMap(row=>[row,{...row,id:row.id+'done',batch_id:row.batch_id+'done',submit_id:'sent'}]);
    });
    await page.setContent(fs.readFileSync(path.join(validation,'workbench.html'),'utf8'));
    const card=page.getByRole('article',{name:'片名 0',exact:true});
    await card.getByRole('img').nth(2).waitFor();
    assert.equal(await page.locator('.scene-card').count(),20);
    assert.equal(await page.locator('.scene-triptych img').count(),60);
    const calls=await page.evaluate(()=>window.__calls.filter(([n])=>n==='scene_preview').map(([,id])=>id));
    assert.equal(calls.length,11);
    assert.equal(new Set(calls.filter(id=>Number(id.split('-')[1])<9)).size,9);
    await card.getByText('净字数 4 · 1 镜 · 约 2.0 秒 · 1 段').waitFor();
    await card.getByText('新稿，AB！').waitFor();
    await card.getByRole('button',{name:'展开全文'}).click();
    await card.getByRole('checkbox').check();
    assert.equal(await page.getByRole('region',{name:'制作单编辑器'}).count(),0);
    const pending=page.locator('.review-item').first();
    await pending.getByText(/用于 20 条/).waitFor();
    await pending.getByRole('button',{name:'查看大图',exact:true}).click();
    await page.getByRole('dialog').getByRole('button',{name:'核对通过'}).click();
    await page.keyboard.press('Escape');
    const audioReview=page.locator('.review-item').filter({has:page.locator('audio[aria-label="参考9.wav"]')});
    await audioReview.getByRole('button',{name:'核对通过'}).click();
    await page.getByText('当前列表全部 11 项素材已核对通过').waitFor();
    assert.equal(await page.getByText('5/5 已核对',{exact:true}).count(),20);
    await page.getByRole('button',{name:'展开查看素材'}).click();
    assert.equal(await page.locator('.review-item audio').count(),2);
    await card.getByRole('button',{name:'查看 / 编辑分镜'}).click();
    assert.ok(await page.getByLabel('完整口播文案').isVisible());
    assert.ok(await card.evaluate(el=>el.classList.contains('editing')));
    assert.equal(await page.getByText('有未保存的修改',{exact:true}).count(),0);
    assert.ok(!await page.getByLabel('生成通道').isVisible());
    await page.getByLabel('完整口播文案').fill('未保存');
    page.once('dialog',d=>d.dismiss());
    await page.getByRole('button',{name:'关闭编辑器'}).click();
    assert.equal(await page.getByLabel('完整口播文案').inputValue(),'未保存');
    page.once('dialog',d=>d.accept());
    await page.getByRole('button',{name:'关闭编辑器'}).click();
    await page.getByLabel('搜索制作单').fill('ab');
    assert.equal(await page.locator('.scene-card').count(),1);
    page.once('dialog',d=>d.accept());
    await card.getByRole('button',{name:'归档到历史'}).click();
    await card.waitFor({state:'detached'});
    await page.getByLabel('显示已归档历史制作单').check();
    await card.getByRole('button',{name:'恢复出历史'}).click();
    await page.getByLabel('显示已归档历史制作单').uncheck();
    await card.waitFor();
    for (const size of [[640,480], [360,640], [640,360]]) {
      await page.evaluate(size => { window.__posterSize = size; }, size);
      for (const library of ['原片库','成片库']) {
        await page.getByRole('button',{name:library,exact:true}).click();
        const media = page.locator('.media-card');
        const cover = media.locator('.video-cover');
        const poster = media.locator('.poster img');
        const checkbox = media.getByRole('checkbox');
        await cover.scrollIntoViewIfNeeded();
        await poster.waitFor();
        assert.deepEqual(await poster.evaluate(async img => {
          await img.decode();
          return [img.naturalWidth, img.naturalHeight];
        }), size);
        const [coverBox,imageBox,checkboxBox,titleBox] = await Promise.all([
          cover.boundingBox(),poster.boundingBox(),checkbox.boundingBox(),media.locator('.check-label strong').boundingBox()
        ]);
        for (const box of [coverBox,imageBox]) {
          assert.ok(box.y + box.height <= Math.min(checkboxBox.y,titleBox.y), library+' 封面遮挡勾选区 '+size);
        }
        await checkbox.click();
        assert.ok(await checkbox.isChecked());
        if (library === '成片库') assert.ok(await page.getByRole('button',{name:'为所选 1 条成片选择手机'}).isEnabled());
        await checkbox.click();
      }
    }
    await page.evaluate(() => { delete window.__posterSize; });
    console.log('PASS: 4:3, 9:16 and 16:9 poster bounds, checkbox clicks and phone selection');
    for (const [name,selector,filter,id] of [
      ['原片库','.media-card','素材项目筛选','p1'], ['我的任务','.task-row','任务来源项目','p1'],
      ['后期制作','.post-table .table-row','后期项目筛选','p1'], ['成片库','.media-card','成片项目或制作单筛选','p1']
    ]) {
      await page.getByRole('button',{name,exact:true}).click();
      if(name==='后期制作') await page.getByLabel('后期版本筛选').selectOption('all');
      await page.locator(selector).first().waitFor();
      assert.equal(await page.getByRole('button',{name:'创作助手',exact:true}).count(),0);
      const project=page.getByLabel(filter,{exact:true});
      assert.equal(await project.locator('option[value="'+id+'"]').count(),0);
      const count=await page.locator(selector).count();
      assert.equal(count,name==='后期制作'?2:1);
      if(name==='原片库') {
        assert.equal(await page.getByRole('button',{name:'来源项目'}).count(),0);
        assert.doesNotMatch(await page.locator(selector).innerText(),/第\s*3\s*组/);
        assert.equal(await page.getByLabel('素材状态筛选').locator('option[value="ir_on"]').count(),0);
      }
      if(name!=='我的任务'){
        await project.selectOption('batch:茶楼');
        assert.equal(await page.locator(selector).count(),count);
      }
      const toggle=page.getByLabel('显示旧版剧集历史');
      assert.equal(await toggle.isChecked(),false);
      await toggle.check();
      const allCount = {'原片库':4,'我的任务':2,'后期制作':4,'成片库':3}[name];
      assert.equal(await page.locator(selector).count(),allCount);
      if (name==='成片库' || name==='原片库') {
        const missing=page.locator(selector).filter({hasText:'本地暂无可播放文件'});
        assert.ok(await missing.getByRole('button',{name:'预览',exact:true}).isDisabled());
      }
      assert.equal(await project.locator('option[value="'+id+'"]').count(),1);
      await toggle.uncheck();
      assert.equal(await page.locator(selector).count(),count);
    }
    await page.getByRole('button',{name:'视频生成',exact:true}).click();
    const drafts=page.getByRole('region',{name:'待确认费用的草稿批次'}), recent=page.getByRole('region',{name:'最近已提交批次'});
    await drafts.getByRole('button',{name:'去核对费用'}).waitFor();
    assert.equal(await recent.getByRole('button').count(),1);
    await page.getByLabel('显示旧版剧集历史').check();
    assert.equal(await drafts.getByRole('button').count(),2);
    assert.equal(await recent.getByRole('button').count(),2);
    assert.ok(!await page.getByLabel('生成方式').isVisible());
    await openLegacyGeneration();
    await page.getByLabel('生成方式').waitFor();
    await page.getByRole('button',{name:'前往双人场景制作'}).click();
    await card.waitFor();
    assert.deepEqual(await page.evaluate(()=>window.__unexpectedCalls || []),[]);
    assert.deepEqual(errors,[]);
    console.log('PASS: Step 4 · 20 cards, 9 unique images and 2 audio previews, shared verification, search, editor, archive and restore, four reversible history filters and batch landing page');
  }
  await step4Regression();
  // Match pywebview.create_window(html=...): an opaque about:blank origin, not secure file://.
  await page.goto('about:blank');
  await page.evaluate(initializeBackend);
  assert.deepEqual(await page.evaluate(()=>({secure:isSecureContext,uuid:typeof crypto.randomUUID})),{secure:false,uuid:'undefined'});
  await page.setContent(fs.readFileSync(path.join(validation,'workbench.html'),'utf8'));
  await enterLegacyNavigation();
  await page.getByRole("heading", { name: "图片组总览", exact: true }).waitFor();
  await page.getByRole("button", {name:"导入与拆解",exact:true}).click();
  assert.equal(await page.locator(".project-card").count(), 1);
  await page.getByRole("button", { name: "来源图片组", exact: true }).click();
  await page.getByRole("button", { name: "查看与编辑" }).click();
  await page.getByRole("dialog").waitFor();
  assert.equal(
    await page.getByLabel("A 人物描述").inputValue(),
    "豪哥，深色外套",
  );
  await page.keyboard.press("Escape");
  await page.getByRole("button", { name: "视频生成", exact: true }).click();
  await openLegacyGeneration();
  await page.getByLabel('台词正文').waitFor();
  await page.getByLabel('生成方式').selectOption('wan');
  await page.getByLabel('万相提示词').fill('月光下的小猫');
  await page.getByRole('button',{name:'准备并查看费用',exact:true}).click();
  await page.getByRole('button',{name:'核对本批费用 · ¥1.50'}).click();
  const wanConfirm = page.getByRole('button',{name:'确认生成本批，合计 ¥1.50'});
  assert.ok(await wanConfirm.isEnabled());
  const wanCall = await page.evaluate(()=>window.__calls.find(c=>c[0]==='workbench_wan_prepare'));
  assert.deepEqual(wanCall[1],{model:'wan3.0-video',duration:5,resolution:'480P',ratio:'adaptive',common_prompt:'月光下的小猫'});
  await page.getByRole('button',{name:'返回调整'}).click();
  await page.getByRole('button',{name:'修改本组草稿'}).click();
  assert.equal(await page.getByLabel('万相提示词').inputValue(), '月光下的小猫');
  await page.getByLabel('生成方式').selectOption('group');
  await page.getByLabel('选择第 1 组').check();
  await page.getByRole('button',{name:'准备并查看费用',exact:true}).click();
  await page.getByRole('button',{name:/核对本批费用/}).waitFor();
  const groupAfterWan = await page.evaluate(()=>window.__calls.filter(c=>c[0]==='workbench_video_create_batch').at(-1));
  assert.equal(groupAfterWan[2].model, 'MiniMax-H3');
  assert.equal(groupAfterWan[3], 'baseline');
  await page.getByRole('button',{name:'另建批次'}).click();
  await page.evaluate(()=>{window.__videoJobs=[];});
  console.log('PASS: editing a Wan text draft and switching directly to group video submits baseline voice');
  await page.getByLabel('台词正文').fill('切页后保留草稿');
  await page.getByRole('button',{name:'导入与拆解',exact:true}).click();
  await page.getByRole('button',{name:'视频生成',exact:true}).click();
  await openLegacyGeneration();
  assert.equal(await page.getByLabel('台词正文').inputValue(),'切页后保留草稿');
  await page.getByLabel('台词正文').fill('');
  await page.getByLabel('台词正文').fill('新台词');
  assert.equal(await page.getByLabel('提交提示词').inputValue(),'原镜头，台词：“新台词”，原声音。');
  await page.getByRole('button',{name:'来源图片组',exact:true}).click();
  await page.getByRole('button',{name:'去生成',exact:true}).click();
  assert.equal(await page.evaluate(()=>window.__calls.filter(v=>v[0]==='workbench_enter_generation').length),0);
  await page.getByRole('button',{name:'手动配置参数',exact:true}).click();
  await page.getByText('完整提示词与高级设置',{exact:true}).click();
  assert.equal(await page.getByLabel('长台词自动分两段，每段 15 秒').isChecked(),true);
  await page.getByLabel('生成渠道',{exact:true}).selectOption('dreamina');
  await page.getByLabel('视频清晰度',{exact:true}).selectOption('1080p');
  assert.equal(await page.getByLabel('视频时长',{exact:true}).getAttribute('max'),'30');
  await page.evaluate(()=>{window.__agentBusy=true;});
  await page.getByRole('button',{name:'准备并查看费用',exact:true}).click();
  await page.getByRole('button',{name:/核对本批费用/}).waitFor();
  const request=await page.evaluate(()=>window.__calls.filter(v=>v[0]==='workbench_video_create_batch').at(-1));
  assert.equal(request[2].model,'seedance_2.5');assert.equal(request[2].resolution,'1080p');
  assert.equal(request[3],'baseline');assert.equal(request[2].auto_split_dialogue,false);assert.equal('use_context_ir' in request[2],false);
  assert.equal(await page.evaluate(()=>window.__calls.filter(v=>v[0].startsWith('workbench_video_approve')).length),0);
  await page.setViewportSize({width:1100,height:700});
  assert.ok(await page.locator('.main-content').evaluate(el=>el.scrollWidth-el.clientWidth<=1));
  await page.screenshot({path:path.resolve(__dirname,'../../validation/video-studio-independent.png')});
  await page.setViewportSize({width:1560,height:920});
  await page.evaluate(()=>{window.__agentBusy=false;});
  await page.getByRole('button',{name:'我的任务',exact:true}).click();
  await page.locator('.task-row').first().waitFor();
  assert.equal(await page.locator('.task-row').count(),4);
  assert.equal(await page.getByLabel('当前项目',{exact:true}).count(),0);
  await page.getByRole('tab',{name:/^待处理/}).click();
  assert.equal(await page.locator('.task-row').count(),1);
  await page.getByRole('button',{name:'查看详情',exact:true}).click();
  await page.getByRole('dialog').waitFor();
  assert.ok((await page.getByRole('dialog').innerText()).includes('下载待处理的提交原文'));
  assert.equal(await page.getByRole('dialog').locator('video').count(),0);
  await page.keyboard.press('Escape');
  await page.getByRole('tab',{name:/^已完成/}).click();
  await page.getByRole('button',{name:'播放 / 详情',exact:true}).click();
  await page.getByRole('dialog').locator('video').waitFor();
  await page.keyboard.press('Escape');
  await page.getByRole('tab',{name:/^全部/}).click();
  await page.getByLabel('搜索任务',{exact:true}).fill('running-id');
  assert.equal(await page.locator('.task-row').count(),1);
  await page.getByLabel('搜索任务',{exact:true}).fill('');
  await page.getByLabel('任务渠道',{exact:true}).selectOption('dreamina');
  assert.equal(await page.locator('.task-row').count(),1);
  assert.ok((await page.locator('.task-row').innerText()).includes('另一集'));
  await page.getByLabel('任务渠道',{exact:true}).selectOption('all');
  await page.setViewportSize({width:1100,height:700});
  await page.locator('.main-content').evaluate(el=>el.scrollTo({top:0}));
  await page.screenshot({path:path.resolve(__dirname,'../../validation/my-tasks.png')});
  assert.ok(await page.locator('.main-content').evaluate(el=>el.scrollWidth-el.clientWidth<=1));
  assert.equal(await page.evaluate(()=>window.__calls.filter(v=>v[0]==='workbench_video_refresh').length),0);
  assert.equal(await page.evaluate(()=>window.__calls.filter(v=>v[0]==='workbench_video_approve').length),0);
  await page.setViewportSize({width:1560,height:920});
  console.log('PASS: My Tasks includes history, pending downloads, per-clip details and playback; filters span projects; viewing never retries or submits');
  assert.equal(await page.evaluate(()=>window.__calls.filter(v=>v[0]==='workbench_legacy_resume').length),0);
  const legacyRow=page.locator('.task-row').filter({hasText:'下载待处理的提交原文'});
  await legacyRow.getByRole('button',{name:'继续旧轮次（查询 / 下载）',exact:true}).click();
  await page.getByRole('status').filter({hasText:'此旧轮次查询结束'}).waitFor();
  assert.deepEqual(await page.evaluate(()=>window.__calls.filter(v=>v[0]==='workbench_legacy_resume')),[['workbench_legacy_resume','current-attention']]);
  assert.equal(await page.locator('.task-row').filter({hasText:'失败任务原文'}).getByRole('button',{name:'继续旧轮次（查询 / 下载）'}).count(),0);
  assert.equal(await page.evaluate(()=>window.__calls.filter(v=>['workbench_video_approve_batch','agent_approve','generation_refresh','generation_download'].includes(v[0])).length),0);
  await page.evaluate(()=>{window.__failApi={workbench_legacy_resume:'旧任务查询超时'};});
  await legacyRow.getByRole('button',{name:'继续旧轮次（查询 / 下载）',exact:true}).click();
  await page.getByRole('alert').filter({hasText:'旧任务查询超时'}).waitFor();
  await page.getByRole('button',{name:'刷新列表',exact:true}).click();
  assert.ok((await page.getByRole('alert').innerText()).includes('旧任务查询超时'));
  await page.evaluate(()=>{window.__failApi={};});
  await legacyRow.getByRole('button',{name:'继续旧轮次（查询 / 下载）',exact:true}).click();
  await page.getByRole('status').filter({hasText:'此旧轮次查询结束'}).waitFor();
  console.log('PASS: legacy task recovery is explicit, bound to the saved item, and never triggered by viewing');
  await page.getByRole('button',{name:'后期制作',exact:true}).click();
  await page.getByLabel('后期版本筛选').selectOption('all');
  await page.locator('.table-row input[type=checkbox]').first().check();
  await page.getByRole("button", { name: "开始 / 继续后期" }).click();
  assert.deepEqual(
    await page.evaluate(() =>
      window.__calls.find((v) => v[0] === "workbench_start_post"),
    ),
    ["workbench_start_post", ["gen1"], true, null],
  );
  await page
    .getByRole("button", { name: "编辑字幕", exact: true })
    .filter({ visible: true })
    .last()
    .click();
  await page.getByRole("dialog").waitFor();
  await page.getByRole("button", { name: "保存字幕并导出新版本" }).click();
  const edit = await page.evaluate(() =>
    window.__calls.filter((v) => v[0] === "workbench_start_post").at(-1),
  );
  assert.equal(edit[1][0], "post1");
  assert.equal(edit[2], false);
  assert.equal(edit[3].revision, "rev1");
  await page.getByRole("button", { name: "成片库", exact: true }).click();
  assert.equal(await page.getByRole("button", {name:"为所选 0 条成片选择手机"}).isDisabled(), true);
  await page.locator(".media-card").getByRole("checkbox").check();
  await page.getByRole("button", {name:"为所选 1 条成片选择手机"}).click();
  assert.equal(await page.getByRole("button", {name:/确认分发/}).isDisabled(), true);
  const planDialog = page.getByRole("dialog", {name:"选择接收手机"});
  await planDialog.getByText("编辑发布计划 · 推荐标题", {exact:true}).click();
  assert.equal(await planDialog.getByLabel("正文", {exact:true}).inputValue(), "推荐正文");
  await planDialog.getByLabel("标题", {exact:true}).fill("字".repeat(20) + "🎬");
  assert.equal(await planDialog.getByText("21/20 字，超出时抖音标题框会截断", {exact:true}).count(), 1);
  await planDialog.getByLabel("标题", {exact:true}).fill("实测标题");
  assert.equal(await planDialog.getByText("4/20 字，超出时抖音标题框会截断", {exact:true}).count(), 1);
  await planDialog.getByLabel("正文", {exact:true}).fill("逐项确认的正文");
  await planDialog.getByRole("button", {name:"套用常用话题"}).click();
  await page.waitForFunction(() => [...document.querySelectorAll(".publish-plan input")].some(el => el.value === "#常用"));
  assert.equal(await planDialog.getByLabel("话题（空格分隔）").inputValue(), "#常用");
  await planDialog.getByLabel("话题（空格分隔）").fill("#历史 #文化");
  await planDialog.getByRole("button", {name:"存为常用话题"}).click();
  await planDialog.getByText("常用话题已保存").waitFor();
  await planDialog.getByLabel("发布方式").selectOption("scheduled");
  await planDialog.getByLabel("定时时间", {exact:false}).fill("2026-12-09T12:30");
  await page.getByLabel("final.mp4 发给 02 号").check();
  assert.match(await page.getByRole("region", {name:"本次发送清单"}).innerText(), /final\.mp4.*02 号/s);
  await page.getByRole("button", {name:"确认分发 · 1 份至 1 台手机"}).click();
  await page.waitForFunction(() => window.__calls.some(v => v[0] === "phone_distribution_start"));
  assert.deepEqual(await page.evaluate(() => window.__calls.find(v => v[0] === "phone_distribution_start")[1]), {"02":["post1"]});
  assert.deepEqual(await page.evaluate(() => window.__calls.find(v => v[0] === "phone_distribution_start")[2].post1),
    {title:"实测标题",caption:"逐项确认的正文",hashtags:["#历史","#文化"],publish_mode:"scheduled",schedule_at:"2026-12-09 12:30"});
  await page.getByRole("region", {name:"本次分发结果"}).getByText("此前已核验，本次跳过").waitFor();
  await planDialog.getByRole("button", {name:"前往技能大全核对发布 →"}).click();
  await page.getByRole("region", {name:"手机分发与发布"}).waitFor();
  await page.getByRole("button", {name:"成片库",exact:true}).click();
  await page.getByRole("button", {name:"分发记录",exact:true}).click();
  await page.locator("summary").filter({hasText:"1 份 · 02 号"}).click();
  await page.getByText("此前已核验，本次跳过").waitFor();
  await page.keyboard.press("Escape");
  assert.equal(await page.getByText("已导出", { exact: true }).count(), 1);
  await page.getByRole("button", { name: "标记验收" }).click();
  await page.getByRole("button", { name: "撤销验收" }).waitFor();
  await page.evaluate(() => {
    window.__publishedFixture = true;
    window.dispatchEvent(new Event("pywebviewready"));
  });
  const publishedCard = page.locator(".media-card").filter({hasText:"published.mp4"});
  await publishedCard.getByText("已发布", {exact:true}).waitFor();
  const publicationFilter = page.getByLabel("发布状态筛选");
  await publicationFilter.selectOption("unpublished");
  assert.equal(await publishedCard.count(), 0);
  await publicationFilter.selectOption("published");
  assert.equal(await page.locator(".media-card").count(), 1);
  await publishedCard.waitFor();
  await publicationFilter.selectOption("all");
  await publishedCard.getByText("01 号 iPhone", {exact:true}).waitFor();
  await publishedCard.getByText("抖音账号 已核验账号", {exact:true}).waitFor();
  await publishedCard.getByRole("button", {name:"预览",exact:true}).click();
  const publishedDetail = page.getByRole("dialog");
  await publishedDetail.getByText("手机相册原片 已移至「最近删除」", {exact:true}).waitFor();
  assert.equal(await publishedDetail.locator("time").getAttribute("datetime"), "2023-11-14T22:13:20.000Z");
  await page.keyboard.press("Escape");
  await page.getByRole("button", {name:"清空选择",exact:true}).click();
  await publishedCard.getByRole("checkbox").check();
  assert.equal(await page.getByRole("button", {name:"为所选 0 条成片选择手机"}).isEnabled(), false);
  await page.getByText("1 条成片已发布，已从手机分发范围排除。", {exact:true}).waitFor();
  await page.locator(".media-card").filter({hasText:"final.mp4"}).getByRole("checkbox").check();
  await page.getByRole("button", {name:"为所选 1 条成片选择手机"}).click();
  const mixedDistribution = page.getByRole("dialog", {name:"选择接收手机"});
  await mixedDistribution.getByText("已发布成片不可再分发", {exact:true}).waitFor();
  for (const slot of ["01", "02"]) {
    assert.equal(await mixedDistribution.getByRole("checkbox", {name:`published.mp4 发给 ${slot} 号`}).isEnabled(), false);
    await mixedDistribution.getByRole("checkbox", {name:`final.mp4 发给 ${slot} 号`}).check();
  }
  assert.equal(await mixedDistribution.getByRole("region", {name:"本次发送清单"}).getByText("published.mp4").count(), 0);
  await mixedDistribution.getByRole("button", {name:"确认分发 · 2 份至 2 台手机",exact:true}).click();
  await mixedDistribution.getByRole("region", {name:"本次分发结果"}).waitFor();
  assert.deepEqual(await page.evaluate(() => window.__calls.filter(v => v[0] === "phone_distribution_start").at(-1)[1]), {"01":["post1"],"02":["post1"]});
  await page.keyboard.press("Escape");
  await page.getByRole("button", {name:"分发记录",exact:true}).click();
  const pendingDistribution = page.getByRole("region", {name:"待处理分发任务"});
  await pendingDistribution.getByText("published.mp4 → 01 号 · 此前排队", {exact:true}).waitFor();
  assert.equal(await pendingDistribution.getByRole("button", {name:"继续分发",exact:true}).count(), 0);
  assert.equal(await pendingDistribution.getByRole("button", {name:"复核后补传",exact:true}).count(), 0);
  await pendingDistribution.getByRole("button", {name:"复核手机",exact:true}).click();
  await page.getByRole("region", {name:"本次分发结果"}).getByText("核查完成", {exact:true}).waitFor();
  assert.deepEqual(await page.evaluate(() => window.__calls.filter(v => v[0] === "phone_distribution_resume")), [["phone_distribution_resume","published-missing",false]]);
  await page.keyboard.press("Escape");
  await page.evaluate(() => {
    window.__publishedFixture = false;
    window.dispatchEvent(new Event("pywebviewready"));
  });
  await publishedCard.waitFor({state:"hidden"});
  await page.evaluate(() => {window.__queueFixture = true; window.dispatchEvent(new Event("pywebviewready"));});
  await page.locator(".media-card").filter({hasText:"queue-18.mp4"}).waitFor();
  await page.getByRole("button",{name:"选择筛选结果",exact:true}).click();
  await page.getByRole("button",{name:"为所选 20 条成片选择手机"}).click();
  await page.getByRole("button",{name:"交替分配给 01 / 02 号"}).click();
  await page.getByText("已加入待分发队列").waitFor();
  await page.getByRole("button",{name:"前往技能大全核对发布 →"}).click();
  const queue = page.getByRole("region",{name:"手机分发与发布"});
  const stats = s => queue.getByRole("group",{name:s+" 号发布统计"});
  for (const s of ["01","02"]) await stats(s).getByText("待分发 10 条",{exact:true}).waitFor();
  await queue.getByText("管理待分发队列与发布计划").click();
  const slotQueue = queue.getByRole("region",{name:"01 号队列"});
  const queueRow = slotQueue.getByRole("listitem").first();
  const firstName = await queueRow.locator("strong").textContent();
  await queueRow.getByRole("button",{name:"下移"}).click();
  await slotQueue.getByRole("listitem").nth(1).getByText(firstName.replace(/^1\./,"2.")).waitFor();
  await queueRow.getByRole("button",{name:"编辑文案"}).click();
  await queueRow.getByRole("button",{name:"恢复推荐文案"}).click();
  await queueRow.getByLabel("标题",{exact:true}).fill("队列草稿");
  await queueRow.getByRole("button",{name:"套用常用话题"}).click();
  await queueRow.getByLabel("发布方式").selectOption("draft");
  await queueRow.getByRole("button",{name:"保存队列文案"}).click();
  const savedPlan = await page.evaluate(() => window.__calls.find(v => v[0] === "publish_queue_plan_save"));
  assert.equal(savedPlan[2].title, "队列草稿");
  assert.equal(savedPlan[2].publish_mode, "draft");
  assert.deepEqual(savedPlan[2].hashtags, ["#历史","#文化"]);
  await slotQueue.getByRole("listitem").last().getByRole("button",{name:"移出队列"}).click();
  await stats("01").getByText("待分发 9 条",{exact:true}).waitFor();
  await queue.getByLabel("02 号队首参与分发").uncheck();
  await queue.getByRole("button",{name:"取出下一批并分发到手机"}).click();
  await stats("01").getByText("待分发 8 条",{exact:true}).waitFor();
  await stats("02").getByText("待分发 10 条",{exact:true}).waitFor();
  assert.deepEqual(await page.evaluate(() => window.__calls.find(v => v[0] === "publish_queue_dispatch_next").slice(1)),
    [["01"],{"01":savedPlan[1]}]);
  await page.getByRole("button",{name:"成片库",exact:true}).click();
  await page.evaluate(() => {window.__queueFixture = false; window.__publishQueue = {"01":[],"02":[]}; window.dispatchEvent(new Event("pywebviewready"));});
  console.log("PASS: Step 5B publication filters, inline schedule and hashtags, direct navigation, 20-item alternating queue, draft edits, reorder, removal and selected head dispatch");
  console.log('PASS: published library items show destination and details, mixed distribution excludes them, published retries are read-only');
  const beforeSkillsViewport = page.viewportSize();
  await page.setViewportSize({width:1072,height:700});
  await page.evaluate(() => {
    window.__douyinBatch = {
      id: "old-preflight", mode: "prepare", status: "finished", confirmable: false, created: 1690000000,
      rows: Array.from({length: 8}, (_, index) => ({
        slot: String(index + 1).padStart(2, "0"),
        status: "blocked",
        video: index ? "已检查的历史视频" : "历史待发视频",
        source: `C:/workbench/${"long-history-path".repeat(28)}.mp4`,
        detail: `检查记录 ${"long-history-detail".repeat(28)}`,
      })),
    };
  });
  await page.getByRole("button", {name:"技能大全",exact:true}).click();
  await page.getByText("2 台在线 / 2 台已绑定", {exact:true}).waitFor();
  const publishSkill = page.getByRole("button", {name:"抖音发布",exact:true});
  assert.equal(await page.getByLabel("选择 01 号发布").isChecked(), true);
  assert.equal(await page.getByLabel("选择 02 号发布").isChecked(), false);
  const phoneRows = page.getByRole("list", {name:"已绑定的手机"}).getByRole("listitem");
  const firstPhone = phoneRows.filter({has:page.getByLabel("选择 01 号发布")});
  const secondPhone = phoneRows.filter({has:page.getByLabel("选择 02 号发布")});
  await firstPhone.getByText("已传待发布：第一条.mp4", {exact:true}).waitFor();
  assert.equal(await firstPhone.getByRole("button", {name:"复核手机"}).count(), 0);
  await secondPhone.getByText("待复核 USB：第二条.mp4", {exact:true}).waitFor();
  await stats("02").getByText("已传待发布 0 条", {exact:true}).waitFor();
  await page.getByLabel("选择 01 号发布").uncheck();
  await secondPhone.getByRole("button", {name:"复核手机",exact:true}).click();
  await secondPhone.getByText("已传待发布：第二条.mp4", {exact:true}).waitFor();
  await stats("02").getByText("待分发 0 条", {exact:true}).waitFor();
  await stats("02").getByText("已传待发布 1 条", {exact:true}).waitFor();
  await stats("02").getByText("已发布 3 条", {exact:true}).waitFor();
  assert.equal(await stats("02").getByRole("checkbox").isDisabled(),true);
  assert.equal(await page.getByLabel("选择 02 号发布").isChecked(),true);
  assert.equal(await secondPhone.getByRole("button", {name:"复核手机"}).count(), 0);
  assert.equal(await page.getByLabel("选择 01 号发布").isChecked(), false);
  assert.deepEqual(await page.evaluate(() => window.__calls.filter(v=>v[0]==="phone_distribution_resume" && v[1]==="pending-slot-02")),
    [["phone_distribution_resume","pending-slot-02",false]]);
  await page.evaluate(()=>{window.__follow="直播间关注"; window.__checkOld=true;});
  await page.getByLabel("刷新设备",{exact:true}).click();
  await page.getByText(/直播间关注中/).first().waitFor();
  assert.ok(await page.getByLabel("选择 01 号发布").isDisabled());
  assert.ok(await page.getByLabel("01 号队首参与分发").isDisabled());
  assert.ok(await page.getByLabel("选择 02 号发布").isEnabled());
  assert.ok(await publishSkill.isEnabled());
  await page.getByRole("button",{name:"重新核验发布结果"}).click();
  await page.getByRole("button",{name:"截取账号主页"}).click();
  await page.getByRole("button",{name:"截取作品详情"}).click();
  const markPublished=page.getByRole("button",{name:"登记为已发布"});
  await markPublished.waitFor();
  assert.ok(await markPublished.isDisabled());
  await page.getByLabel(/已核实原账号/).check();
  await markPublished.click();
  await markPublished.waitFor({state:'hidden'});
  assert.deepEqual(await page.evaluate(()=>window.__calls.filter(v=>v[0].startsWith("douyin_review_"))),
    [["douyin_review_capture","old","02","rev",null],["douyin_review_capture","old","02","rev","profile"],
     ["douyin_review_confirm","old","02","rev","work",true]]);
  await page.evaluate(()=>{delete window.__follow;});
  await page.getByLabel("刷新设备",{exact:true}).click();
  await page.getByLabel("选择 01 号发布").check();
  await page.getByLabel("选择 02 号发布").check();
  await page.getByLabel("选择 02 号发布").uncheck();
  await page.getByRole("button", {name:"测投屏截图"}).click();
  await page.getByText("01 号 · 截图正常 200×450").waitFor();
  assert.equal(await page.evaluate(() => window.__calls.some(v => v[0] === "douyin_publish_start")), false);
  const cleanupSkill = page.getByRole("button", {name:"清理已发布原片",exact:true});
  const cleanupHistory = page.getByRole("button", {name:"清理记录",exact:true});
  const cleanupDialog = page.getByRole("dialog", {name:"已发布原片清理结果",exact:true});
  const publishProgress = page.getByRole("region", {name:"抖音发布进度"});
  const historicalReport = publishProgress.getByRole("button", {name:"展开上次发布报告",exact:true});
  await historicalReport.waitFor();
  const skillsPage = page.locator(".main-content");
  const skillsFrame = await skillsPage.boundingBox();
  for (const entry of [publishSkill, cleanupSkill]) {
    const box = await entry.boundingBox();
    assert.ok(box && box.y >= skillsFrame.y && box.y + box.height <= skillsFrame.y + skillsFrame.height + 1);
  }
  assert.equal(await historicalReport.getAttribute("aria-expanded"), "false");
  assert.equal(await publishProgress.getByText("视频 历史待发视频", {exact:true}).count(), 0);
  assert.ok(await skillsPage.evaluate(el => el.scrollWidth - el.clientWidth <= 1));
  await historicalReport.click();
  await publishProgress.getByText("视频 历史待发视频", {exact:true}).waitFor();
  await publishProgress.locator("summary").first().click();
  assert.ok(await skillsPage.evaluate(el => el.scrollWidth - el.clientWidth <= 1));
  await publishProgress.getByRole("button", {name:"收起发布报告",exact:true}).click();
  assert.equal(await publishProgress.getByText("视频 历史待发视频", {exact:true}).count(), 0);
  const publishConfirm = page.getByRole("button", {name:/^确认公开发布/});
  assert.equal(await publishConfirm.count(), 0);
  assert.equal(await page.getByLabel("当前项目", {exact:true}).count(), 0);
  await page.evaluate(() => {
    window.__holdPublishStart = true;
    window.__tones = 0;
    window.AudioContext = class {
      state = "running";
      currentTime = 0;
      resume() {return Promise.resolve();}
      close() {return Promise.resolve();}
      createOscillator() {return {frequency:{},connect(){},start(){window.__tones++;},stop(){}};}
      createGain() {return {gain:{setValueAtTime(){},exponentialRampToValueAtTime(){}},connect(){}};}
    };
  });
  const mute = page.getByLabel("预检提示音静音");
  await mute.check();
  await mute.uncheck();
  await publishSkill.click();
  await page.waitForFunction(() => typeof window.__releasePublishStart === "function");
  assert.equal(await cleanupSkill.isEnabled(), false);
  assert.equal(await cleanupHistory.isEnabled(), true);
  await cleanupHistory.click();
  await cleanupDialog.getByText("暂无清理记录。", {exact:true}).waitFor();
  await page.keyboard.press("Escape");
  await cleanupDialog.waitFor({state:"hidden"});
  await page.evaluate(() => window.__releasePublishStart());
  await publishProgress.getByText("检查中", {exact:true}).waitFor();
  assert.equal(await publishConfirm.count(), 0);
  assert.deepEqual(await page.evaluate(() => window.__calls.filter(v => ["douyin_publish_start","douyin_publish_confirm"].includes(v[0]))), [["douyin_publish_start",["01"]]]);
  await page.evaluate(() => {
    window.__douyinBatch.status = "finished";
    window.__douyinBatch.confirmable = true;
    Object.assign(window.__douyinBatch.rows[0], {step:"ready",step_label:"选片已核对，等待确认",
      generated:true,has_prepared_preview:true,has_cover_preview:true});
    window.__douyinBatch.rows[1] = {slot:"02",status:"blocked",detail:"图库里没有待发布视频"};
  });
  await publishProgress.getByText("可发布 · 已选片", {exact:true}).waitFor();
  for (const alt of ["目标成片封面","手机选片页"]) await publishProgress.getByRole("img", {name:alt,exact:true}).waitFor();
  await publishProgress.getByRole("progressbar", {name:"01 号发布步骤"}).waitFor();
  await publishProgress.getByText(/需声明内容由 AI 生成/).waitFor();
  await publishProgress.getByText("抖音账号 测试账号", {exact:true}).waitFor();
  await publishProgress.getByText("视频 IMG_0001.MOV", {exact:true}).waitFor();
  await publishProgress.getByText("图库里没有待发布视频", {exact:true}).waitFor();
  await page.waitForFunction(() => window.__tones === 1);
  await page.evaluate(() => {window.__failApi = {douyin_publish_confirm:"检测到手机已息屏或锁屏，请解锁手机停留在原选片页后重新点击确认发布"};});
  await publishConfirm.click();
  await page.getByRole("alert").filter({hasText:"请解锁手机"}).waitFor();
  await publishProgress.getByRole("img",{name:"手机选片页",exact:true}).waitFor();
  await page.evaluate(() => {window.__failApi = {};});
  await page.getByRole("button", {name:"确认公开发布 1 台",exact:true}).click();
  await publishProgress.getByText("已尝试提交 · 待核查", {exact:true}).waitFor();
  assert.equal(await publishProgress.getByText("已发布", {exact:true}).count(), 0);
  assert.deepEqual(await page.evaluate(() => window.__calls.filter(v => v[0] === "douyin_publish_confirm")),
    [["douyin_publish_confirm","douyin-preflight"],["douyin_publish_confirm","douyin-preflight"]]);
  assert.equal(await page.evaluate(() => window.__tones), 1);
  console.log("PASS: Step 5B read-only screen probe, individual phones, live step, two confirmation images, one completion tone and same-batch unlock retry");
  await page.evaluate(() => {
    window.__douyinBatch.status = "finished";
    Object.assign(window.__douyinBatch.rows[0], {status:"published", detail:"作品列表已核验"});
  });
  await publishProgress.getByText("已发布", {exact:true}).waitFor();
  await publishProgress.getByText("作品列表已核验", {exact:true}).waitFor();
  assert.equal(await publishConfirm.count(), 0);
  assert.equal(await page.evaluate(() => window.__calls.filter(v => v[0] === "douyin_auto_cleanup_start").length), 0);
  const cleanupScope = await cleanupSkill.getAttribute("aria-describedby");
  const scopeText = await page.locator(`[id="${cleanupScope}"]`).innerText();
  assert.match(scopeText, /已核验抖音作品对应的相册原片移至「最近删除」，保留未发布内容/);
  assert.match(scopeText, /开启 iCloud 照片时，删除会同步到同一 Apple 账户的设备/);
  await cleanupHistory.click();
  await cleanupDialog.getByText("暂无清理记录。", {exact:true}).waitFor();
  assert.equal(await page.evaluate(() => window.__calls.filter(v => v[0] === "douyin_auto_cleanup_start").length), 0);
  await page.keyboard.press("Escape");
  await page.evaluate(() => {
    window.__holdCleanupStart = true;
    window.__douyinBatch = {
      id:"preflight-before-cleanup", mode:"prepare", status:"finished", confirmable:true, created:1700000001,
      rows:[{slot:"01",status:"ready",account:"测试账号",video:"IMG_0001.MOV"}],
    };
  });
  await page.getByRole("button", {name:"刷新设备",exact:true}).click();
  await historicalReport.click();
  await publishConfirm.waitFor();
  assert.equal(await publishConfirm.isEnabled(), true);
  for (const [mode, label, schedule] of [["draft", "存草稿", ""], ["scheduled", "定时发布", "2026-12-08 18:30"]]) {
    await page.evaluate(([publish_mode, schedule_at]) => {
      window.__douyinBatch.rows[0].publish_plan = {title:"测试标题", caption:"确认的正文", hashtags:["#认知"], publish_mode, schedule_at};
    }, [mode, schedule]);
    await page.getByRole("button", {name:"刷新设备",exact:true}).click();
    await publishProgress.getByRole("button", {name:"确认"+label+" 1 台", exact:true}).waitFor();
    const planLine = publishProgress.getByText(/标题 测试标题.*文案 确认的正文.*#认知/);
    assert.ok((await planLine.innerText()).includes(label + (schedule ? " " + schedule : "")));
    assert.equal(await publishConfirm.count(), 0);
  }
  await page.evaluate(() => { delete window.__douyinBatch.rows[0].publish_plan; });
  await page.getByRole("button", {name:"刷新设备",exact:true}).click();
  await publishConfirm.waitFor();
  await cleanupSkill.click();
  await page.waitForFunction(() => typeof window.__releaseCleanupStart === "function");
  assert.equal(await page.getByRole("button", {name:"抖音发布",exact:true,includeHidden:true}).isEnabled(), false);
  assert.equal(await page.getByRole("button", {name:"确认公开发布 1 台",exact:true,includeHidden:true}).isEnabled(), false);
  await page.evaluate(() => window.__releaseCleanupStart());
  const cleanupResult = cleanupDialog.getByRole("region", {name:"逐台原片清理结果"});
  await cleanupResult.getByText("已找到发布记录，正在核对原片", {exact:true}).waitFor();
  await cleanupResult.getByText("手机离线，跳过本次操作", {exact:true}).waitFor();
  assert.deepEqual(await page.evaluate(() => window.__calls.filter(v => v[0] === "douyin_auto_cleanup_start")), [["douyin_auto_cleanup_start"]]);
  assert.equal(await cleanupDialog.getByRole("checkbox").count(), 0);
  assert.equal(await cleanupDialog.getByRole("button", {name:/确认/}).count(), 0);
  assert.equal(await cleanupResult.getByText("已移至最近删除", {exact:true}).count(), 0);
  await page.evaluate(() => {
    window.__autoCleanupBatch.status = "finished";
    Object.assign(window.__autoCleanupBatch.rows[0], {cleanup_status:"deleted",cleanup_detail:"最近删除相簿已核验"});
    Object.assign(window.__douyinBatch.rows[0], {status:"stale",detail:"该手机相册已清理，请重新检查待发布成片"});
  });
  const completedPhone = cleanupResult.getByRole("listitem").filter({hasText:"01 号 iPhone"});
  await completedPhone.getByText("已移至最近删除", {exact:true}).waitFor();
  await completedPhone.getByText("相册原片 IMG_0001.MOV", {exact:true}).waitFor();
  await completedPhone.getByText("抖音账号 测试账号", {exact:true}).waitFor();
  await completedPhone.getByText("最近删除相簿已核验", {exact:true}).waitFor();
  await page.keyboard.press("Escape");
  await publishProgress.getByText("需要重新检查", {exact:true}).waitFor();
  await publishProgress.getByText("该手机相册已清理，请重新检查待发布成片", {exact:true}).waitFor();
  assert.equal(await publishConfirm.count(), 0);
  await page.evaluate(() => {
    window.__earlierCleanupBatch = {
      id: "earlier-cleanup",
      status: "finished",
      created: 1700000001,
      rows: [
        {slot:"01",cleanup_status:"blocked",cleanup_detail:"核验超时"},
        {slot:"02",cleanup_status:"deleted",cleanup_detail:"早前核验成功",album_filename:"IMG_0992.MOV"},
      ],
    };
  });
  await cleanupHistory.click();
  await completedPhone.getByText("已移至最近删除", {exact:true}).waitFor();
  const earlierCleanup = cleanupDialog.getByRole("region", {name:"较早清理记录"});
  const earlierBatchSummary = earlierCleanup.locator("summary");
  await earlierBatchSummary.getByText("2 条记录", {exact:true}).waitFor();
  assert.equal(await earlierBatchSummary.count(), 1);
  assert.equal(await earlierCleanup.locator("details").evaluate(el => el.open), false);
  await earlierBatchSummary.click();
  await earlierCleanup.getByText("核验超时", {exact:true}).waitFor();
  const earlierPhone = earlierCleanup.getByRole("listitem").filter({hasText:"02 号 iPhone"});
  await earlierPhone.getByText("相册原片 IMG_0992.MOV", {exact:true}).waitFor();
  await earlierPhone.getByText("已移至最近删除", {exact:true}).waitFor();
  assert.equal(await page.evaluate(() => window.__calls.filter(v => v[0] === "douyin_auto_cleanup_start").length), 1);
  await page.keyboard.press("Escape");
  await page.getByRole("button",{name:"发布中心",exact:true}).click();
  await page.getByText(/字幕摘录 · 如果没有天赋/).waitFor();
  await page.getByLabel("发布账号",{exact:true}).selectOption("旧账号");
  assert.equal(await page.locator(".pub-record").count(),1);
  await page.getByRole("button",{name:"补录历史",exact:true}).click();
  assert.ok(await page.getByRole("button",{name:"确认补录"}).isDisabled());
  await page.getByLabel(/已在抖音核对原账号/).check();
  await page.getByLabel("补录标题").fill("已核实作品");
  assert.ok(await page.getByRole("button",{name:"确认补录"}).isDisabled());
  await page.getByRole("button",{name:"取消",exact:true}).click();
  await page.locator(".pub-stats button").filter({hasText:/已传待发布\s*2/}).click();
  await page.getByText("早期分发作品",{exact:true}).waitFor();
  assert.equal(await page.locator(".pub-record").count(),2);
  await page.getByLabel("搜索发布记录").fill("早期");
  await page.getByRole("button",{name:"预检这一条"}).click();
  await page.getByText(/跨账号文案相同/).waitFor();
  const confirmChosen = page.getByRole("button",{name:"确认公开发布 1 台",exact:true});
  assert.ok(await confirmChosen.isDisabled());
  await page.getByLabel(/已核对相似作品/).check();
  assert.ok(await confirmChosen.isEnabled());
  assert.deepEqual(await page.evaluate(()=>window.__calls.filter(v=>v[0]==="douyin_prepare_selected")),
    [["douyin_prepare_selected","02","chosen",false]]);
  assert.equal(await page.evaluate(()=>window.__calls.filter(v=>v[0]==="douyin_publish_confirm").length),2);
  await stats("02").getByText("已发布 3 条",{exact:true}).click();
  await page.getByText(/字幕摘录 · 如果没有天赋/).waitFor();
  assert.equal(await page.getByLabel("发布手机").inputValue(),"02");
  console.log("PASS: publication history, manual guard, transfer selection and similarity review without submission");
  await page.setViewportSize(beforeSkillsViewport);
  console.log('PASS: publish and cleanup lock each other immediately, recheck stale preflight, and preserve read-only cleanup history');
  await page.getByRole("button", {name:"成片库",exact:true}).click();
  await page.evaluate(() => {
    window.__postRows = [{id:"scene-post",kind:"post",available:true,project_id:"scene-tested",project_name:"茶楼 Finale",
      path:"TeaRoom.MP4",status:"complete",group_number:0}];
    window.__rawProjects = [{id:"scene-tested",name:"茶楼 Finale"}];
    window.dispatchEvent(new Event("pywebviewready"));
  });
  const libraryProject = page.getByLabel("成片项目或制作单筛选");
  await libraryProject.selectOption("scene-tested");
  await page.getByPlaceholder("搜索项目或组号").fill("fINALE");
  assert.equal(await page.locator(".media-card").count(), 1);
  await page.getByPlaceholder("搜索项目或组号").fill("");
  await libraryProject.selectOption("all");
  await page.getByRole("button",{name:"选择筛选结果",exact:true}).click();
  await page.getByRole("button",{name:"为所选 2 条成片选择手机"}).click();
  await page.getByLabel("final.mp4 发给 01 号").check();
  await page.getByLabel("TeaRoom.MP4 发给 02 号").check();
  const crowded = page.getByRole("alert").filter({hasText:"逐条选择预检"});
  assert.equal(await crowded.count(),0);
  await page.getByLabel("TeaRoom.MP4 发给 01 号").check();
  await crowded.waitFor();
  assert.ok(await page.getByRole("button",{name:/确认分发/}).isEnabled());
  await page.getByLabel("TeaRoom.MP4 发给 01 号").uncheck();
  assert.equal(await crowded.count(),0);
  await page.keyboard.press("Escape");
  await page.evaluate(() => { delete window.__postRows; delete window.__rawProjects; });
  assert.equal(await page.getByRole("button", { name: "创作助手", exact: true }).count(), 0);
  await page.getByRole("button", {name:"导入与拆解",exact:true}).click();
  await page.getByRole("button", { name: "创作助手", exact: true }).click();

  await page.getByText("Agent 已连接", {exact: true}).waitFor();
  assert.equal(await page.evaluate(() => window.__calls.filter(v => v[0] === "agent_models").length), 0);
  await page.getByRole("button", { name: "设置", exact: true }).click();
  await page.getByRole("heading", { name: "chuli 后期流程" }).waitFor();
  const wanCard = page.getByRole("heading", {name:"万相 3.0 / 阿里云百炼 API Key"}).locator("..");
  const wanSecret = wanCard.locator("input");
  assert.equal(await wanSecret.getAttribute("type"), "password");
  await wanSecret.fill("sk-ui-fixture");
  await wanCard.getByRole("button", {name:"保存到本机"}).click();
  await wanCard.getByText("万相专用文件 · 格式正确").waitFor();
  await wanCard.getByRole("button", {name:"检查配置状态"}).click();
  assert.equal(await wanSecret.inputValue(), "");
  assert.ok(!(await wanCard.innerText()).includes("sk-ui-fixture"));
  assert.deepEqual(await page.evaluate(()=>window.__calls.filter(c=>["wan_key_status","wan_save_key"].includes(c[0]))),
    [["wan_save_key","sk-ui-fixture"],["wan_key_status"]]);
  await page.setViewportSize({ width: 1100, height: 700 });
  assert.equal(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth,
    ),
    true,
  );
  await page.screenshot({
    path: path.resolve(__dirname, "../../validation/workbench-small.png"),
  });
  await page.setViewportSize({ width: 1560, height: 920 });
  assert.ok(await page.locator(".agent-panel").evaluate(el => el.classList.contains("closed")));
  await page.getByRole("button", {name: "导入与拆解", exact: true}).click();
  await page.screenshot({
    path: path.resolve(__dirname, "../../validation/workbench-projects.png"),
  });
  assert.deepEqual(errors, []);
  await page.setViewportSize({ width: 820, height: 520 });
  const mainNavCount = await page.locator("nav > .nav-item").count();
  for (let index = 0; index <= mainNavCount; index++) {
    await page.locator('.nav-item').nth(index).click();
    const overflow = await page.locator('.main-content').evaluate(el => el.scrollWidth - el.clientWidth);
    assert.ok(overflow <= 1, `Page ${index} overflows the small window by ${overflow}px`);
  }
  await page.getByRole('button', {name: '创作助手', exact: true}).click();
  assert.ok(await page.locator('.agent-panel').evaluate(el => el.getBoundingClientRect().right <= window.innerWidth));
  assert.deepEqual(errors, []);
  console.log(
    "PASS: five pages, preserved prompt, Context-IR, exact fee confirmation, exact post scope, caption version, review state, Agent panel, 1100px layout",
  );
  await page.getByRole('button', {name: '收起助手'}).click();
  await page.getByRole('button', {name: '导入与拆解', exact: true}).click();
  await page.locator('.main-content').evaluate(el => el.scrollTo({top: el.scrollHeight}));
  await page.getByRole('button', {name: '新建项目', exact: true}).click();
  await page.locator('.analysis-source').filter({hasText: '刚导入的视频'}).waitFor();
  assert.equal(await page.locator('.project-card').count(), 21);
  const analyze = page.getByRole('button', {name: '分析视频', exact: true});
  assert.ok(await analyze.evaluate(el => {
    const r = el.getBoundingClientRect(); return r.top >= 0 && r.bottom <= window.innerHeight;
  }), 'Analysis must be visible after import in a small window with many projects');
  await analyze.click();
  assert.deepEqual(await page.evaluate(() => window.__calls.filter(v => v[0] === 'start_analysis').at(-1)), ['start_analysis', '0', '', false]);
  await page.getByRole('button', {name: '来源图片组', exact: true}).click();
  await page.getByRole('button', {name: '分析视频', exact: true}).click();
  await page.getByRole('heading', {name: '分析当前视频'}).waitFor();
  await page.screenshot({path: path.join(validation, 'analysis-entry-small.png')});
  assert.deepEqual(errors, []);
  console.log('PASS: imported video analysis visible at 820x520 above 21 projects; correct API arguments; groups return to analysis');
  await page.getByRole('button', {name: '创作助手', exact: true}).click();
  await page.getByPlaceholder('描述你想完成的工作…').fill('切换后继续用之前的台词');
  const modelLabel = page.getByText('gpt-6.3-astra · 中等', {exact: true});
  await modelLabel.waitFor();
  await page.evaluate(() => { window.__agentBusy = true; });
  await page.getByRole('button', {name: '停止', exact: true}).waitFor();
  await page.getByLabel('当前项目', {exact: true}).selectOption('other');
  await page.getByText('当前浏览：另一个项目。本轮继续处理原项目，完成后下一条消息使用当前项目。').waitFor();
  assert.equal(await page.getByPlaceholder('描述你想完成的工作…').inputValue(), '切换后继续用之前的台词');
  assert.ok(await modelLabel.isVisible());
  assert.equal(await page.getByText('之前确认的台词与音色', {exact: true}).count(), 1);
  await page.getByRole('button', {name: '停止', exact: true}).click();
  assert.deepEqual(await page.evaluate(() => window.__calls.filter(v => v[0] === 'agent_stop').at(-1)), ['agent_stop', 'imported']);
  await page.getByRole('button', {name: '发送', exact: true}).click();
  const sent = await page.evaluate(() => window.__calls.filter(v => v[0] === 'agent_send').at(-1));
  assert.equal(sent[1], '切换后继续用之前的台词');
  assert.deepEqual(sent.slice(2, 4), ['gpt-6.3-astra', 'medium']);
  assert.equal(sent[5], 'other');
  assert.equal(await page.evaluate(() => window.__calls.filter(v => v[0] === 'agent_new_chat').length), 0);
  assert.deepEqual(errors, []);
  console.log('PASS: active project switch retains chat, draft and model; stop targets original project; next message targets selected project');
  await page.evaluate(() => { window.__disconnected = true; });
  await page.getByRole('button', {name: '重新连接 Agent'}).waitFor();
  assert.equal(await page.evaluate(() => window.__calls.filter(v => v[0] === 'agent_models').length), 0);
  await page.getByRole('button', {name: '重新连接 Agent'}).click();
  await page.getByText('Agent 已连接', {exact: true}).waitFor();
  assert.equal(await page.evaluate(() => window.__calls.filter(v => v[0] === 'agent_models').length), 1);
  console.log('PASS: connected state requires no clicks across steps; actual disconnect exposes manual reconnect');
  await page.getByRole('button', {name: '收起助手'}).click();
  await page.evaluate(() => { window.__overviewFixtures = true; });
  await page.getByRole('button', {name: '图片组总览', exact: true}).click();
  await page.getByRole('button', {name: '刷新总览', exact: true}).click();
  assert.equal(await page.locator('.overview-group').count(), 2);
  assert.equal(await page.getByLabel('当前项目', {exact: true}).count(), 0);
  await page.getByLabel('搜索全部素材').fill('另一集');
  assert.equal(await page.locator('.overview-group').count(), 1);
  await page.getByLabel('搜索全部素材').fill('');
  await page.getByRole('button', {name: '选择筛选结果', exact: true}).click();
  await page.getByText('已选 2 组 · 跨 2 个项目', {exact:true}).waitFor();
  await page.getByRole('button', {name: '导入与拆解', exact: true}).click();
  await page.getByRole('button', {name: '图片组总览', exact: true}).click();
  await page.getByText('已选 2 组 · 跨 2 个项目', {exact:true}).waitFor();
  await page.locator('.overview-group').first().locator('.overview-shot').first().scrollIntoViewIfNeeded();
  await page.waitForFunction(() => window.__calls.some(v => v[0] === 'workbench_group_image' && v[1] === 'p1'));
  await page.locator('.overview-group').last().locator('.overview-shot').first().scrollIntoViewIfNeeded();
  await page.waitForFunction(() => window.__calls.some(v => v[0] === 'workbench_group_image' && v[1] === 'p1') && window.__calls.some(v => v[0] === 'workbench_group_image' && v[1] === 'other'));
  const imageCalls = await page.evaluate(() => window.__calls.filter(v => v[0] === 'workbench_group_image'));
  assert.ok(imageCalls.some(c => c[1] === 'p1' && c[2] === 'g1'));
  assert.ok(imageCalls.some(c => c[1] === 'other' && c[2] === 'g1'));
  await page.getByRole('tab', {name:'全部生成视频', exact:true}).click();
  assert.equal(await page.locator('.media-card').count(), 2);
  await page.getByLabel('素材状态筛选').selectOption('assembly');
  assert.equal(await page.locator('.media-card').count(), 1);
  await page.getByRole('button', {name:'提示词与素材', exact:true}).click();
  await page.getByRole('dialog').waitFor();
  await page.keyboard.press('Escape');
  await page.locator('.media-card input[type=checkbox]').check();
  await page.getByRole('button', {name:'选中 1 条送后期', exact:true}).click();
  assert.equal(await page.getByLabel('后期项目筛选').inputValue(), 'all');
  await page.getByRole('button', {name: '图片组总览', exact: true}).click();
  await page.setViewportSize({width: 820, height: 520});
  assert.ok(await page.locator('.main-content').evaluate(el => el.scrollWidth <= el.clientWidth + 1));
  await page.setViewportSize({width: 1440, height: 900});
  await page.getByRole('tab', {name: '全部图片组', exact: true}).click();
  await page.screenshot({path: path.join(validation,'overview-groups.png')});
  assert.deepEqual(errors, []);
  console.log('PASS: global groups from both projects, scoped image APIs, persistent cross-project selection, assembly filters, cross-project post handoff, compact layout');
  await page.evaluate(() => { window.__assemblyFixture = true; });
  await page.getByRole('button', {name: '刷新总览', exact: true}).click();
  await page.getByRole('tab', {name:'全部生成视频',exact:true}).click();
  await page.getByLabel('素材状态筛选').selectOption('assembly');
  await page.getByText('完整拼接', {exact:true}).waitFor();
  assert.equal(await page.locator('.media-card').count(),1);
  const postStartsBeforeHandoff = await page.evaluate(() => window.__calls.filter(v => v[0] === 'workbench_start_post').length);
  await page.locator('.media-card input[type=checkbox]').check();
  await page.getByRole('button', {name: '选中 1 条送后期', exact:true}).click();
  assert.equal(await page.evaluate(() => window.__calls.filter(v => v[0] === 'workbench_start_post').length), postStartsBeforeHandoff);
  await page.getByText('阿里云转写与真实时间轴', {exact:false}).waitFor();
  assert.equal(await page.locator('.table-row').filter({hasText:'完整拼接'}).count(), 1);
  assert.equal(await page.getByText('ChatCut 转写与时间轴', {exact:false}).count(), 0);
  await page.screenshot({path:path.join(validation,'aliyun-post-flow.png')});
  assert.deepEqual(errors, []);
  console.log('PASS: generation defaults to assembly, optional source parts, combined output post handoff, Aliyun caption flow');
  // A global card carries its explicit source into the independent form, even while Agent is busy.
  await page.getByRole('button', {name:'图片组总览',exact:true}).click();
  await page.getByRole('tab', {name:'全部图片组',exact:true}).click();
  const before = await page.evaluate(()=>window.__calls.length);
  await page.evaluate(()=>{window.__agentBusy=true;});
  await page.locator('.overview-group').filter({hasText:'另一集'}).getByRole('button',{name:'仅生成本组',exact:true}).click();
  await openLegacyGeneration();
  await page.getByLabel('台词正文').waitFor();
  assert.equal(await page.getByLabel('素材来源',{exact:true}).inputValue(),'other');
  assert.equal(await page.locator('.video-source input').isChecked(),true);
  await page.getByRole('button',{name:'准备并查看费用',exact:true}).click();
  const handoff = await page.evaluate(()=>window.__calls.filter(c=>c[0]==='workbench_video_create_batch').at(-1));
  assert.deepEqual(handoff[1],[{project_id:'other',group_id:'g1'}]);
  assert.equal(await page.evaluate(n=>window.__calls.slice(n).filter(c=>['select_project','workbench_enter_generation','agent_send','workbench_video_approve'].includes(c[0])).length,before),0);
  await page.getByRole('button',{name:'图片组总览',exact:true}).click();
  await page.getByRole('button',{name:'查看第一集第1组',exact:true}).click();
  await page.getByRole('dialog').getByRole('button',{name:'仅生成本组',exact:true}).click();
  await openLegacyGeneration();
  await page.getByLabel('台词正文').waitFor();
  assert.equal(await page.getByLabel('素材来源',{exact:true}).inputValue(),'p1');
  console.log('PASS: overview card and detail hand off exact cross-project selection while Agent runs; no implicit submission');

  await page.evaluate(()=>{window.__agentBusy=false;window.__failApi={workbench_video_jobs:'测试状态读取失败',workbench_group_image:'测试图片读取失败',workbench_video_sources:'测试来源读取失败'};});
  await page.getByRole('button',{name:'刷新素材来源',exact:true}).click();
  await page.getByText(/素材来源加载失败：.*测试来源读取失败/).waitFor();
  assert.equal(await page.getByRole('button',{name:'准备并查看费用',exact:true}).isEnabled(),false);
  await page.evaluate(()=>{window.__failApi={workbench_post_settings:'测试后期配置失败'};});
  await page.getByRole('button',{name:'后期制作',exact:true}).click();
  await page.getByText(/后期配置加载失败：.*测试后期配置失败/).waitFor();
  assert.equal(await page.getByRole('button',{name:'开始 / 继续后期',exact:true}).isEnabled(),false);
  await page.evaluate(()=>{window.__failApi={};});
  await page.getByRole('button',{name:'重试后期配置',exact:true}).click();
  await page.getByText(/后期配置加载失败/).waitFor({state:'hidden'});
  assert.deepEqual(await page.evaluate(()=>window.__unexpectedCalls || []),[]);

  // Full reload clears the saved form, exercising the initial configuration failure.
  await page.goto('about:blank');
  await page.evaluate(initializeBackend);
  await page.setContent(fs.readFileSync(path.join(validation,'workbench.html'),'utf8'));
  await enterLegacyNavigation();
  await page.getByRole('heading',{name:'图片组总览',exact:true}).waitFor();
  await page.evaluate(()=>{window.__failApi={workbench_video_preset:'测试配置读取失败'};});
  await page.getByRole('button',{name:'视频生成',exact:true}).click();
  await openLegacyGeneration();
  await page.getByText(/生成配置加载失败：.*测试配置读取失败/).waitFor();
  await page.evaluate(()=>{window.__failApi={};});
  await page.getByRole('button',{name:'重试生成配置',exact:true}).click();
  await openLegacyGeneration();
  await page.getByLabel('台词正文').waitFor();
  await page.getByRole('button',{name:'来源图片组',exact:true}).click();
  await page.evaluate(()=>{window.__failApi={workbench_group_image:'测试图片读取失败'};});
  await page.getByRole('button',{name:'去生成',exact:true}).click();
  await page.getByRole('region',{name:'本次生成范围'}).scrollIntoViewIfNeeded();
  await page.getByRole('button',{name:'重试图片 A',exact:true}).waitFor();
  await page.evaluate(()=>{window.__failApi={};});
  await page.getByRole('button',{name:'重试图片 A',exact:true}).click();
  await page.getByRole('img',{name:'参考图 A',exact:true}).waitFor();
  assert.deepEqual(await page.evaluate(()=>window.__unexpectedCalls || []),[]);
  assert.deepEqual(errors,[]);
  console.log('PASS: failed preset/source/image/status/post reads show actionable errors and retry successfully');
  // Reproduce the reported bug through the actual overview selection and creation controls.
  await page.getByRole('button',{name:'图片组总览',exact:true}).click();
  await page.getByRole('button',{name:'选择筛选结果',exact:true}).click();
  await page.getByRole('button',{name:'生成所选 2 组视频',exact:true}).click();
  await openLegacyGeneration();
  await page.getByText('本次生成：2 组 · 2 个来源',{exact:true}).waitFor();
  assert.equal(await page.locator('.selected-source-list > div').count(),2);
  const batchBefore=await page.evaluate(()=>window.__calls.length);
  // A local setup error must surface and release the button, without calling the backend.
  await page.evaluate(()=>{window.__originalRandomValues=crypto.getRandomValues.bind(crypto);crypto.getRandomValues=()=>{throw new Error('测试随机数初始化失败');};});
  await page.getByRole('button',{name:'准备并查看费用',exact:true}).click();
  await page.getByText(/创建尚未开始：.*测试随机数初始化失败/).waitFor();
  assert.equal(await page.getByRole('button',{name:'准备并查看费用',exact:true}).isEnabled(),true);
  assert.equal(await page.evaluate(n=>window.__calls.slice(n).filter(c=>c[0]==='workbench_video_create_batch').length,batchBefore),0);
  await page.evaluate(()=>{crypto.getRandomValues=window.__originalRandomValues;});

  await page.getByRole('button',{name:'我的任务',exact:true}).click();
  await page.getByRole('button',{name:'视频生成',exact:true}).click();
  await openLegacyGeneration();
  await page.getByText('本次生成：2 组 · 2 个来源',{exact:true}).waitFor();
  await page.getByLabel('素材来源',{exact:true}).selectOption('other');
  assert.equal(await page.locator('.video-source input').isChecked(),true);
  await page.getByRole('button',{name:'使用成功模板',exact:true}).click();
  await page.setViewportSize({width:820,height:620});
  assert.ok(await page.locator('.main-content').evaluate(el=>el.scrollWidth<=el.clientWidth+1));
  await page.screenshot({path:path.join(validation,'batch-generation-scope.png')});
  await page.getByRole('button',{name:'准备并查看费用',exact:true}).click();
  await page.getByText('2 个完整视频 · 2 段',{exact:true}).waitFor();
  const batchCall=await page.evaluate(n=>window.__calls.slice(n).find(c=>c[0]==='workbench_video_create_batch'),batchBefore);
  assert.deepEqual(batchCall[1],[{project_id:'p1',group_id:'g1'},{project_id:'other',group_id:'g1'}]);
  assert.equal(batchCall[2].use_context_ir,true);
  assert.match(batchCall[4],/^[a-f0-9]{32}$/);
  assert.equal(await page.getByRole('button',{name:'准备并查看费用',exact:true}).count(),0);
  assert.equal(await page.evaluate(n=>window.__calls.slice(n).filter(c=>['select_project','workbench_video_approve','workbench_video_approve_batch','workbench_start_post'].includes(c[0])).length,batchBefore),0);
  // A pending creation survives unmount/remount and cannot be submitted twice.
  await page.getByRole('button',{name:'图片组总览',exact:true}).click();
  await page.getByRole('button',{name:'生成所选 2 组视频',exact:true}).click();
  await page.evaluate(()=>{window.__holdCreation=true;});
  const pendingBefore=await page.evaluate(()=>window.__calls.filter(c=>c[0]==='workbench_video_create_batch').length);
  await page.getByRole('button',{name:'准备并查看费用',exact:true}).click();
  await page.waitForFunction(()=>!!window.__releaseCreation);
  await page.getByRole('button',{name:'我的任务',exact:true}).click();
  await page.getByRole('button',{name:'视频生成',exact:true}).click();
  await openLegacyGeneration();
  assert.equal(await page.getByRole('button',{name:'正在准备本批…',exact:true}).isEnabled(),false);
  await page.evaluate(()=>{window.__holdCreation=false;window.__releaseCreation();delete window.__releaseCreation;});
  await page.getByText('2 个完整视频 · 2 段',{exact:true}).waitFor();
  assert.equal(await page.evaluate(()=>window.__calls.filter(c=>c[0]==='workbench_video_create_batch').length),pendingBefore+1);
  await page.getByRole('button',{name:'我的任务',exact:true}).click();
  await page.getByRole('button',{name:'视频生成',exact:true}).click();
  await page.getByText('2 个完整视频 · 2 段',{exact:true}).waitFor();
  // A new handoff during creation must be preserved even when IDs are identical.
  await page.getByRole('button',{name:'图片组总览',exact:true}).click();
  await page.getByRole('button',{name:'生成所选 2 组视频',exact:true}).click();
  await page.evaluate(()=>{window.__holdCreation=true;});
  await page.getByRole('button',{name:'准备并查看费用',exact:true}).click();
  await page.waitForFunction(()=>!!window.__releaseCreation);
  await page.getByRole('button',{name:'图片组总览',exact:true}).click();
  await page.getByRole('button',{name:'生成所选 2 组视频',exact:true}).click();
  await page.evaluate(()=>{window.__holdCreation=false;window.__releaseCreation();delete window.__releaseCreation;});
  await page.getByRole('button',{name:'准备并查看费用',exact:true}).waitFor();
  await openLegacyGeneration();
  await page.getByText('本次生成：2 组 · 2 个来源',{exact:true}).waitFor();
  // Partial failure retains only the failed source for an explicit retry.
  await page.getByRole('button',{name:'图片组总览',exact:true}).click();
  await page.getByRole('button',{name:'生成所选 2 组视频',exact:true}).click();
  await page.evaluate(()=>{window.__failGroup='p1';});
  await page.getByRole('button',{name:'准备并查看费用',exact:true}).click();
  await page.getByText(/测试单组失败/).waitFor();
  await page.getByRole('button',{name:'处理未完成的图片组',exact:true}).click();
  await page.getByText('本次生成：1 组 · 1 个来源',{exact:true}).waitFor();
  assert.equal(await page.locator('.selected-source-list > div').count(),1);
  await page.evaluate(()=>{delete window.__failGroup;});
  await page.getByRole('button',{name:'准备并查看费用',exact:true}).click();
  await page.getByText('1 个完整视频 · 1 段',{exact:true}).waitFor();
  // Only the active creation is included; two segments are one complete video in order.
  await page.evaluate(()=>{
    const base=window.__videoJobs.at(-1);
    base.references = [
      {type:'image',role:'男主',token:'<Picture 1>'},
      {type:'image',role:'聆听者',token:'<Picture 2>'},
      {type:'audio',role:'音色',token:'<Audio 1>'},
      {type:'image',role:'场景',token:'<Picture 3>'},
      {type:'audio',role:'配角音色',token:'<Audio 2>'},
    ];
    window.__videoJobs=[
      {...base,id:'part-2',part:2,part_count:2,prompt:'台词：“第二段实际台词”',card:{id:'card-2',ceiling:155,available_credits:500,sufficient:true,provider:'compshare'}},
      {...base,id:'part-1',part:1,part_count:2,prompt:'台词：“第一段实际台词”',card:{id:'card-1',ceiling:155,available_credits:500,sufficient:true,provider:'compshare'}},
      {...base,id:'other-batch',batch_id:'other-batch',creation_id:'another-creation',part:1,part_count:1,card:{id:'other-card',ceiling:999,available_credits:9999,sufficient:true,provider:'compshare'}},
    ];
  });
  await page.getByRole('button',{name:'刷新记录',exact:true}).click();
  await page.getByText('1 个完整视频 · 2 段',{exact:true}).waitFor();
  assert.equal(await page.locator('.video-studio .complete-video').count(),1);
  assert.deepEqual(await page.locator('.video-studio .video-dialogue').allTextContents(),['第一段实际台词','第二段实际台词']);
  await page.getByRole('button',{name:'我的任务',exact:true}).click();
  await page.getByRole('button',{name:'视频生成',exact:true}).click();
  await page.getByRole('button',{name:/核对本批费用.*310/}).click();
  const quoteReview=page.getByRole('dialog');
  await quoteReview.getByText('第一段实际台词',{exact:true}).waitFor();
  await quoteReview.getByText('<Picture 3> · 场景图',{exact:true}).waitFor();
  await quoteReview.getByText('<Audio 2> · 配角音色',{exact:true}).waitFor();
  assert.equal(await quoteReview.locator('.video-review-images img').count(),3);
  assert.equal(await quoteReview.locator('audio').count(),2);
  const bounds=await quoteReview.boundingBox();assert.ok(bounds.y>=0 && bounds.y+bounds.height<=620);
  const footer=await quoteReview.locator('.dialog-footer').boundingBox();assert.ok(footer.y+footer.height<=620);
  await page.screenshot({path:path.join(validation,'batch-confirmation.png')});
  // A new unrelated quote never enlarges this batch's confirmation.
  await page.evaluate(()=>window.__videoJobs.push({...window.__videoJobs[2],id:'new-unrelated'}));
  await quoteReview.getByRole('button',{name:'确认生成本批，合计 310 积分',exact:true}).click();
  await quoteReview.waitFor({state:'hidden'});
  const paid=await page.evaluate(()=>window.__calls.filter(c=>c[0]==='workbench_video_approve_batch').at(-1));
  assert.deepEqual(new Set(paid[1].map(c=>c.job_id)),new Set(['part-1','part-2']));
  assert.equal(paid[2],await page.evaluate(()=>window.__videoJobs[0].creation_id));
  assert.equal(await page.evaluate(()=>window.__videoJobs.find(j=>j.id==='other-batch').phase),'awaiting_approval');
  // The backend advances independently: the page must reflect retry, stale, and delivery
  // states without a manual refresh, download request, or a second submission.
  const autoBefore=await page.evaluate(()=>window.__calls.length);
  await page.evaluate(()=>window.__videoJobs.slice(0,2).forEach(j=>{j.phase='retry_wait';j.task_status='completed';j.platform_complete=true;j.local_available=false;j.complete_ready=false;j.tracking={stage:'download',auto_follow:true,last_checked_at:Date.now()/1000,next_attempt_at:Date.now()/1000+30,retry_counts:{download:1}};}));
  await page.getByText('平台已生成 2/2 段 · 本地已下载 0/2 段 · 完整视频 0/1 条',{exact:true}).waitFor();
  await page.getByText('连接暂时中断，后台会自动重试，无需手动刷新。',{exact:true}).waitFor();
  assert.equal(await page.getByRole('button',{name:/继续原任务/}).count(),0);
  assert.equal(await page.getByRole('button',{name:/核对本批费用/}).count(),0);
  await page.evaluate(()=>{const j=window.__videoJobs[0];j.task_status='running';j.platform_complete=false;j.tracking={...j.tracking,stage:'query',stale:true};});
  await page.getByText('上次状态已过期，不能据此判断平台仍在生成。',{exact:true}).waitFor();
  await page.screenshot({path:path.join(validation,'video-auto-retry.png')});
  await page.evaluate(()=>window.__videoJobs.slice(0,2).forEach(j=>{j.phase='downloaded';j.task_status='downloaded';j.platform_complete=true;j.local_available=true;j.complete_ready=true;j.complete_id='complete-fixture';j.complete_url='data:video/mp4;base64,';j.complete_output='test-complete.mp4';j.tracking={stage:'done',last_checked_at:Date.now()/1000};}));
  await page.getByText('平台已生成 2/2 段 · 本地已下载 2/2 段 · 完整视频 1/1 条',{exact:true}).waitFor();
  assert.equal(await page.locator('.video-delivery video').count(),1);
  await page.getByRole('button',{name:'打开所在文件夹',exact:true}).waitFor();
  assert.equal(await page.evaluate(n=>window.__calls.slice(n).filter(c=>['workbench_video_refresh','workbench_video_approve_batch','workbench_video_create_batch','workbench_start_post'].includes(c[0])).length,autoBefore),0);
  console.log('PASS: automatic polling renders separate platform/download/assembly progress, transient retry and stale status, then complete playback without manual refresh or payment');
  await page.getByRole('button', {name:'前往原片库',exact:true}).click();
  assert.equal(await page.locator('.nav-item.active').innerText(), '原片库');
  assert.equal(await page.getByRole('tab',{name:'全部图片组'}).count(), 0);
  assert.equal(await page.locator('.overview-stats').count(), 0);
  await page.locator('.media-card').first().waitFor();
  await page.getByRole('button', {name:'视频生成',exact:true}).click();
  // Restore only mocked unsubmitted rows to exercise stale cards and aggregate balances.
  await page.evaluate(()=>window.__videoJobs.slice(0,2).forEach(j=>{j.phase='awaiting_approval';delete j.submit_id;for(const key of ['task_status','platform_complete','local_available','complete_ready','complete_id','complete_url','complete_output','tracking'])delete j[key];}));
  await page.getByRole('button',{name:'刷新记录',exact:true}).click();
  await page.getByRole('button',{name:/核对本批费用.*310/}).click();
  await page.evaluate(()=>{window.__videoJobs[0].card.id='requoted';});
  await quoteReview.getByText('任务或报价状态已变化，请返回并重新核对。',{exact:true}).waitFor();
  assert.equal(await quoteReview.getByRole('button',{name:'确认生成本批，合计 310 积分',exact:true}).isEnabled(),false);
  await quoteReview.getByRole('button',{name:'返回调整',exact:true}).click();
  await page.evaluate(()=>window.__videoJobs.slice(0,2).forEach(j=>{j.card.available_credits=200;}));
  await page.getByRole('button',{name:'刷新记录',exact:true}).click();
  await page.getByRole('button',{name:/核对本批费用.*310/}).click();
  await quoteReview.getByText('本批合计超出余额或费用卡不可用，请充值后重新报价。',{exact:true}).waitFor();
  assert.equal(await quoteReview.getByRole('button',{name:'确认生成本批，合计 310 积分',exact:true}).isEnabled(),false);
  await quoteReview.getByRole('button',{name:'返回调整',exact:true}).click();
  // Editing a complete group invalidates both quotes and restores its requested content.
  await page.getByRole('button',{name:'修改本组草稿',exact:true}).click();
  await openLegacyGeneration();
  await page.getByLabel('台词正文').waitFor();
  assert.ok(await page.evaluate(()=>window.__videoJobs.slice(0,2).every(j=>j.phase==='canceled' && j.card===null)));
  assert.equal(await page.evaluate(n=>window.__calls.slice(n).filter(c=>c[0]==='workbench_video_approve_batch').length,batchBefore),1);
  // A missing review blocks creation instead of asking the user to assert cleanliness.
  const checksBefore=await page.evaluate(()=>window.__calls.filter(c=>c[0]==='workbench_video_create_batch').length);
  await page.evaluate(()=>{window.__checkResult={ready:false,missing:[{}],errors:[]};});
  await page.getByRole('button',{name:'准备并查看费用',exact:true}).click();
  await page.getByText(/图片检查尚未全部通过/).waitFor();
  assert.equal(await page.evaluate(()=>window.__calls.filter(c=>c[0]==='workbench_video_create_batch').length),checksBefore);
  await page.evaluate(()=>{delete window.__checkResult;const base=window.__videoJobs[2];window.__tasksOverride=[{...base,id:'video-job:'+base.id,job_id:base.id,project_id:base.source_project_id,project_name:'历史批次',category:'draft',status_label:'待提交',queue_phase:'awaiting_approval',submitted:false,references:[],created_at:1794748500,prompt:'提交原文'.repeat(1000)}];});
  await page.getByRole('button',{name:'我的任务',exact:true}).click();
  await page.getByLabel('任务批次').selectOption('another-creation');
  await page.getByRole('button',{name:'查看详情',exact:true}).click();
  const detail=page.getByRole('dialog');
  const detailBounds=await detail.boundingBox();assert.ok(detailBounds.y>=0 && detailBounds.y+detailBounds.height<=620);
  await detail.getByRole('button',{name:'关闭详情',exact:true}).click();
  await page.getByRole('button',{name:'继续本批',exact:true}).click();
  await page.getByText('批次 another-',{exact:true}).waitFor();
  assert.equal(await page.evaluate(()=>window.__calls.filter(c=>c[0]==='workbench_video_create_batch').length),checksBefore);
  await page.getByRole('button',{name:'我的任务',exact:true}).click();
  await page.getByRole('button',{name:'修改草稿（重新报价）',exact:true}).click();
  await openLegacyGeneration();
  await page.getByLabel('台词正文').waitFor();
  assert.equal(await page.evaluate(()=>window.__videoJobs.find(j=>j.id==='other-batch').phase),'canceled');
  console.log('PASS: failed automatic checks block creation; task batch filters, bounded long details, resume without creation and complete-group editing');
  // Recycle and restore remain available without switching the current project.
  await page.getByRole('button',{name:'图片组总览',exact:true}).click();
  await page.getByRole('button',{name:'移入回收站',exact:true}).click();
  await page.getByRole('dialog').getByRole('button',{name:'确认操作',exact:true}).click();
  await page.getByText('成功 2 组，失败 0 组',{exact:true}).waitFor();
  assert.equal(await page.locator('.overview-group').count(),0);
  await page.getByLabel('素材状态筛选').selectOption('trash');
  assert.equal(await page.locator('.overview-group').count(),2);
  await page.getByRole('button',{name:'选择筛选结果',exact:true}).click();
  await page.getByRole('button',{name:'恢复所选图片组',exact:true}).click();
  await page.getByRole('dialog').getByRole('button',{name:'确认操作',exact:true}).click();
  await page.getByRole('dialog').waitFor({state:'hidden'});
  await page.getByLabel('素材状态筛选').selectOption('all');
  assert.equal(await page.locator('.overview-group').count(),2);
  await page.getByRole('button',{name:'选择筛选结果',exact:true}).click();
  await page.screenshot({path:path.join(validation,'batch-overview-compact.png')});
  assert.deepEqual(errors,[]);
  assert.deepEqual(await page.evaluate(()=>window.__unexpectedCalls || []),[]);
  console.log('PASS: cross-project batch handoff, repeated group IDs, saved scope, partial failure retry, exact payment preview, reversible deletion and compact UI');
  await page.getByRole('button',{name:'双人场景制作',exact:true}).click();
  await page.getByRole('button',{name:'新建制作单'}).click();
  await page.getByLabel("完整口播文案").fill("口播原文");
  const beforeDraft=await page.evaluate(()=>window.__calls.length);
  await page.getByRole("button",{name:"1 · 生成两版对白"}).click();
  await page.getByRole("button",{name:"采用主角直接开场"}).waitFor();
  assert.equal(await page.getByLabel("完整口播文案").inputValue(),"口播原文");
  await page.locator(".scene-astra").screenshot({path:path.join(validation,"astra-proposals.png")});
  await page.getByRole("button",{name:"采用主角直接开场"}).click();
  assert.equal(await page.getByLabel("排镜用对白").inputValue(),"A：来了吗？\nB：来了。");
  assert.equal(await page.getByLabel("完整口播文案").inputValue(),"口播甲");
  assert.equal(await page.evaluate(n=>window.__calls.slice(n).some(([k])=>/scene_(save|enqueue|generate_asset)/.test(k)),beforeDraft),false);
  await page.getByLabel('制作单名称').fill('场景回归');
  await page.getByLabel('A · 主角',{exact:true}).fill('甲');
  await page.getByLabel('B · 配角',{exact:true}).fill('乙');
  await page.getByLabel('场景设定',{exact:true}).fill('茶室窗边');
  await page.getByRole("button",{name:"2 · 按选定对白排镜"}).click();
  const replace = page.getByRole("button",{name:"替换分镜、定妆词和导演记录"});
  await replace.waitFor();
  assert.equal(await page.getByLabel('台词',{exact:true}).inputValue(),"");
  await page.getByLabel("制作单名称").fill("草稿已改");
  assert.equal(await replace.count(),0);
  await page.getByLabel("制作单名称").fill("场景回归");
  await page.getByRole("button",{name:"2 · 按选定对白排镜"}).click();
  await replace.click();
  assert.equal(await page.getByLabel('台词',{exact:true}).inputValue(),"来了吗？");
  await page.getByRole("button",{name:"3 · 复核当前分镜"}).click();
  await page.getByRole("button",{name:"记录复核建议"}).click();
  await page.getByText("用 Codex 内置生图生成单张素材").click();
  await page.getByRole("button",{name:"生成统一场景图"}).click();
  await page.getByRole("button",{name:"绑定到当前制作单"}).waitFor();
  assert.equal(await page.evaluate(n=>window.__calls.slice(n).some(([k])=>/scene_(save|enqueue|verify_asset)/.test(k)),beforeDraft),false);
  console.log('PASS: Astra draft requires explicit adoption, invalidates stale suggestions, preserves manual asset review');
  await page.getByLabel('台词',{exact:true}).fill('我来说，你听。');
  await page.getByLabel('画面拍谁').selectOption('B');
  await page.getByText('第 1 段 · 镜头 1 · 预计 3 秒').waitFor();
  await page.getByText('高级选项与单条工具',{exact:true}).click();
  assert.ok(await page.getByRole('button',{name:'导出制作包'}).isDisabled());
  await page.getByRole('button',{name:'保存制作单'}).click();
  await page.getByText('制作单已保存',{exact:true}).waitFor();
  await page.getByRole('button',{name:'图片组总览',exact:true}).click();
  await page.getByRole('button',{name:'双人场景制作',exact:true}).click();
  await page.getByRole('button',{name:'查看 / 编辑分镜'}).click();
  await page.getByText('高级选项与单条工具',{exact:true}).click();
  assert.equal(await page.getByLabel('画面拍谁').inputValue(),'B');
  assert.equal(await page.getByLabel('说话人').inputValue(),'A');
  await page.screenshot({path:path.join(validation,'scene-production.png')});
  assert.deepEqual(errors,[]);
  console.log('PASS: scene draft keeps speaker and visible character independent after reopening');
  assert.equal(await page.getByLabel('分辨率',{exact:true}).inputValue(),'480P');
  assert.equal(await page.getByLabel('生成通道').inputValue(),'wan');
  assert.equal(await page.getByLabel('单段时长上限').inputValue(),'30');
  assert.equal(await page.getByLabel('画幅',{exact:true}).inputValue(),'4:3');
  assert.equal(await page.getByLabel('提示词智能优化（prompt_extend）').isChecked(),false);
  assert.ok(await page.getByLabel('附带配角音色',{exact:true}).isChecked());
  await page.getByLabel('生成通道').selectOption('compshare');
  assert.equal(await page.getByLabel('单段时长上限').inputValue(),'15');
  assert.ok(await page.getByLabel('Context-IR',{exact:true}).isChecked());
  assert.ok(!(await page.getByLabel('附带配角音色',{exact:true}).isChecked()));
  await page.getByLabel('镜头 1 秒数').fill('12.5');
  await page.getByLabel('在此处分段').check();
  await page.getByLabel('机位与运镜',{exact:true}).fill('中景缓推');
  const sceneRefs = page.locator('.scene-reference');
  for(let i=0;i<4;i++) {
    const ref=sceneRefs.nth(i);
    await ref.getByRole('button',{name:/导入图片|导入音频/}).click();
    await ref.getByText('待核对',{exact:true}).waitFor();
    await ref.getByRole('button',{name:'核对通过'}).click();
    await ref.getByText('已锁定',{exact:true}).waitFor();
  }
  await page.getByRole('button',{name:'预览分段任务与绑定'}).click();
  await page.getByText('<Picture 1> <Picture 2> <Picture 3> <Audio 1>',{exact:true}).waitFor();
  const beforeEnqueue = await page.evaluate(()=>window.__calls.length);
  await page.getByRole('button',{name:'送入生成队列（去确认费用）'}).click();
  await page.getByRole('heading',{name:'本次批次',exact:true}).waitFor();
  const sceneCalls = await page.evaluate(n=>window.__calls.slice(n),beforeEnqueue);
  assert.equal(sceneCalls.filter(c=>c[0]==='scene_enqueue').length,1);
  assert.equal(sceneCalls.find(c=>c[0]==='scene_enqueue')[2].include_b_audio,false);
  assert.ok(!sceneCalls.some(c=>c[0]==='workbench_video_approve'));
  console.log('PASS: scene asset locks, half-second shots, one-audio preview and enqueue without approval');
  await page.getByRole('button',{name:'双人场景制作',exact:true}).click();
  await page.getByRole('button',{name:'查看 / 编辑分镜'}).click();
  await page.getByText('高级选项与单条工具',{exact:true}).click();
  await page.getByText('准备生图提示词与声线', {exact:true}).click();
  const voiceHints = page.getByText(/万相 3\.0 直接提取已绑定参考音频的原声/);
  assert.equal(await voiceHints.count(), 0);
  await page.getByLabel('主角声线描述').fill('沉稳偏低');
  await page.getByLabel('生成通道').selectOption('wan');
  assert.equal(await voiceHints.count(), 1);
  assert.equal(await page.getByLabel('主角声线描述').inputValue(), '沉稳偏低');
  await page.getByLabel('镜头 1 秒数').fill('28');
  await page.locator('.scene-reference').nth(4).getByRole('button',{name:'导入音频'}).click();
  await page.locator('.scene-reference').nth(4).getByRole('button',{name:'核对通过'}).click();
  assert.equal(await voiceHints.count(), 2);
  await page.getByLabel('配角声线描述').fill('清亮少年');
  await page.getByLabel('附带配角音色', {exact:true}).uncheck();
  assert.equal(await voiceHints.count(), 1);
  assert.equal(await page.getByLabel('配角声线描述').inputValue(), '清亮少年');
  await page.getByLabel('附带配角音色', {exact:true}).check();
  await page.getByRole('button',{name:'预览分段任务与绑定'}).click();
  await page.getByText('预计共 ¥8.40（目录价估算，实际以千问账单为准）',{exact:true}).waitFor();
  await page.getByText('图片1 图片2 图片3 音频1 音频2',{exact:true}).waitFor();
  const startWanScene = await page.evaluate(()=>window.__calls.length);
  await page.getByRole('button',{name:'送入生成队列（去确认费用）'}).click();
  await page.getByRole('button',{name:'核对本批费用 · ¥8.40'}).click();
  const sceneCard=page.getByRole('dialog');
  await sceneCard.getByRole('heading',{name:'场景回归',exact:true}).waitFor();
  assert.equal(await sceneCard.locator('figure img').count(),3);
  assert.equal(await sceneCard.locator('audio').count(),2);
  const queuedCalls=await page.evaluate(n=>window.__calls.slice(n),startWanScene);
  const options=queuedCalls.find(c=>c[0]==='scene_enqueue')[2];
  assert.deepEqual({...options,revision:0},{revision:0,channel:'wan',resolution:'480P',ratio:'4:3',limit:30,
    use_context_ir:true,prompt_extend:false,include_b_audio:true});
  assert.ok(!queuedCalls.some(c=>c[0]==='workbench_video_approve_batch'));
  await sceneCard.getByRole('button',{name:'确认生成本批，合计 ¥8.40'}).click();
  await sceneCard.waitFor({state:'hidden'});
  assert.deepEqual(await page.evaluate(()=>window.__calls.filter(c=>c[0]==='workbench_video_approve_batch').at(-1)),
    ['workbench_video_approve_batch',[{job_id:'scene-wan',card_id:'scene-card',ceiling:840}],'scene-wan-batch']);
  console.log('PASS: Wan scene defaults, five reference previews, CNY estimate and exact approval');
  const batchStart = await page.evaluate(()=>window.__calls.length);
  await page.getByRole('button',{name:'双人场景制作',exact:true}).click();
  await page.getByRole('button',{name:'导入批量 JSON'}).click();
  await page.getByText('已导入 2 张制作单',{exact:true}).waitFor();
  const list = page.getByRole('region',{name:'制作单列表'});
  assert.equal(await list.locator('input:checked').count(),2);
  assert.equal(await list.getByLabel('按批次筛选').inputValue(),'换装茶楼');
  await list.getByText('茶楼甲 · 待补绑 统一场景图').waitFor();
  await list.getByRole('article',{name:'茶楼甲',exact:true}).getByRole('button',{name:'查看 / 编辑分镜'}).click();
  assert.ok(await list.getByRole('button',{name:'批量送入生成队列'}).isEnabled());
  await page.getByLabel('制作单名称').fill('暂未保存');
  await list.getByText('当前制作单有未保存修改，请先保存后再批量入队').waitFor();
  assert.ok(await list.getByRole('button',{name:'批量送入生成队列'}).isDisabled());
  page.once('dialog',d=>d.accept());
  await page.getByRole('button',{name:'重新载入',exact:true}).click();
  await page.waitForFunction(()=>document.querySelector('.scene-editor h2')?.textContent.includes('茶楼甲'));
  await page.getByRole('button',{name:'复制当前单'}).click();
  await list.getByRole('article',{name:'茶楼甲（副本）'}).waitFor();
  page.once('dialog',d=>d.accept());
  await page.getByRole('button',{name:'删除当前单'}).click();
  await list.getByRole('article',{name:'茶楼甲（副本）'}).waitFor({state:'detached'});
  await list.getByLabel('批量换图槽位').selectOption('scene_image');
  await list.getByRole('button',{name:'批量套用图片'}).click();
  await page.getByText('已为 2 张制作单套用图片').waitFor();
  await list.getByRole('button',{name:'批量预览总费用与警告'}).click();
  await list.getByText('已预览 2/2 张 · 预计 ¥8.40 + 70 积分').waitFor();
  await list.getByRole('button',{name:'批量送入生成队列'}).click();
  await page.getByText('模拟桥接中断',{exact:true}).waitFor();
  await list.getByRole('button',{name:'批量送入生成队列'}).click();
  await page.getByRole('heading',{name:'2 个完整视频 · 2 段'}).waitFor();
  await page.getByRole('button',{name:'另建批次'}).click();
  const drafts=page.getByRole('region',{name:'待确认费用的草稿批次'});
  const merged=drafts.locator('.row').filter({hasText:'待确认 2 段'}).filter({hasText:'茶楼'});
  assert.match(await merged.innerText(),/2 条/);
  await merged.getByRole('button',{name:'去核对费用'}).click();
  await page.getByRole('button',{name:/核对本批费用/}).click();
  const batchCalls=await page.evaluate(n=>window.__calls.slice(n),batchStart);
  const requests=batchCalls.filter(c=>c[0]==='scene_enqueue_batch');
  assert.equal(requests.length,2);
  assert.deepEqual(requests[0],requests[1]);
  assert.deepEqual(requests[0][1],[{sheet_id:'batch-0',revision:2},{sheet_id:'batch-1',revision:2}]);
  assert.ok(!batchCalls.some(c=>c[0]==='workbench_video_approve_batch'));
  const batchDialog=page.getByRole('dialog');
  await batchDialog.getByText(/合计 ¥8.40/).first().waitFor();
  await batchDialog.getByRole('button',{name:/确认生成本批/}).click();
  await batchDialog.waitFor({state:'hidden'});
  const approvals=await page.evaluate(n=>window.__calls.slice(n).filter(c=>c[0]==='workbench_video_approve_batch'),batchStart);
  assert.equal(approvals.length,1);
  assert.equal(approvals[0][2],'scene-merged');
  assert.deepEqual(approvals[0][1].map(c=>c.ceiling).sort((a,b)=>a-b),[70,840]);
  console.log('PASS: mixed scene batch import, copy, trash, shared image, preview, retry, draft discovery and one exact approval');
  await page.getByRole('button', {name:'原片库', exact:true}).click();
  await page.evaluate(()=>{window.__wanLibrary=true;});
  await page.getByRole('button',{name:'刷新总览'}).click();
  const wanRaw = page.locator('.media-card').filter({hasText:'万相回归原片 0'});
  await wanRaw.waitFor();
  assert.equal(await wanRaw.getByRole('button',{name:'来源项目'}).count(), 0);
  assert.doesNotMatch(await wanRaw.innerText(), /Context-IR|第\s*0?1\s*组/);
  const linkedWanRaw = page.locator('.media-card').filter({hasText:'万相回归原片 1'});
  assert.equal(await linkedWanRaw.getByRole('button',{name:'来源项目'}).count(), 1);
  await wanRaw.getByRole('button',{name:'提示词与素材'}).click();
  assert.doesNotMatch(await page.getByRole('dialog').innerText(), /Context-IR|第\s*0?1\s*组/);
  await page.keyboard.press('Escape');
  const handoffStart = await page.evaluate(() => window.__calls.length);
  await wanRaw.getByRole('checkbox').check();
  await linkedWanRaw.getByRole('checkbox').check();
  assert.ok(await page.getByRole('button',{name:'选中 2 条送后期',exact:true}).isDisabled());
  await page.getByText(/无法批量送后期.*没有音轨（1 条）/).waitFor();
  assert.equal(await linkedWanRaw.getByRole('button',{name:'送后期',exact:true}).count(),0);
  await wanRaw.getByRole('button',{name:'送后期',exact:true}).click();
  const postFilter = page.getByLabel('后期版本筛选');
  assert.equal(await postFilter.inputValue(),'all');
  const checkedRows = page.locator('.table-row').filter({has:page.locator('input:checked')});
  assert.equal(await checkedRows.count(),1);
  assert.match(await checkedRows.innerText(),/万相回归原片 0/);
  await page.getByRole('button',{name:'清空选择',exact:true}).click();
  await page.getByRole('button',{name:'原片库',exact:true}).click();
  await page.getByRole('button',{name:'后期制作',exact:true}).click();
  assert.equal(await postFilter.inputValue(),'pending');
  await page.getByText(/当前展示未超清原片/).waitFor();
  assert.match(await page.locator('.table-row').innerText(),/740×554/);
  assert.equal(await checkedRows.count(),0);
  await postFilter.selectOption('pending2k');
  await page.getByRole('button',{name:'查看全部待后期'}).click();
  assert.equal(await postFilter.inputValue(),'pending');
  await page.locator('.table-row').filter({hasText:'万相回归原片 0'}).waitFor();
  assert.ok(!await page.evaluate(n=>window.__calls.slice(n).some(c=>c[0]==='workbench_start_post'),handoffStart));
  await page.getByRole('button',{name:'原片库',exact:true}).click();
  await page.evaluate(()=>{window.__wanLibrary=false;});
  await page.getByRole('button',{name:'刷新总览'}).click();
  console.log('PASS: Wan single-card handoff preselects only its row, mixed selection explains blockers, 480P fallback and empty-state switch never start post');
  await page.evaluate(() => {
    const base = {kind:'upscale', project_name:'换牌桌',project_id:'scene-abc',available:true,status:'downloaded',
                  width:2560,height:1440,duration:8,qc_status:'approved',group_number:0};
    window.__postRows = [
      {...base,id:'low',kind:'generation',model:'wan3.0-video',width:854,height:480,path:'480.mp4'},
      {...base,id:'repaired',kind:'repair',width:854,height:480,path:'修音.mp4'},
      {...base,id:'smaller',width:960,height:540,path:'小尺寸.mp4'},
      {...base,id:'native',kind:'generation',model:'wan3.0-video',path:'2K原片.mp4'},
      {...base,id:'old2k',path:'旧版.mp4'},
      {...base,id:'old-export',kind:'post',source_kind:'upscale',source_id:'old2k',source_path:'旧版.mp4',status:'complete',captions:true},
      {...base,id:'ready2k',width:1920,height:1438,path:'WINK_ABC.mp4'},
      {...base,id:'other2k',project_id:'scene-other',project_name:'换座位',width:1480,height:1108,path:'other.mp4'}
    ];
  });
  await page.getByRole('button',{name:'刷新总览'}).click();
  await page.getByRole('button',{name:'后期制作',exact:true}).click();
  assert.equal(await postFilter.inputValue(), 'pending2k');
  assert.equal(await page.locator('.table-row').count(),2);
  assert.equal(await page.locator('.table-row :checked').count(),0);
  await page.getByRole('button',{name:'全选当前筛选结果'}).click();
  assert.equal(await page.locator('.table-row :checked').count(),2);
  await page.getByLabel('后期项目筛选').selectOption('scene-abc');
  assert.equal(await page.locator('.table-row :checked').count(),0);
  await page.getByLabel('搜索后期视频').fill('wink_abc');
  await page.getByRole('button',{name:'全选当前筛选结果'}).click();
  assert.match(await page.locator('.table-row').innerText(), /已通过/);
  await page.getByRole('button',{name:'开始 / 继续后期',exact:true}).click();
  assert.deepEqual(await page.evaluate(()=>window.__calls.filter(c=>c[0]==='workbench_start_post').at(-1)[1]), ['ready2k']);
  assert.equal(await page.locator('.table-row :checked').count(),0);
  await page.getByLabel('搜索后期视频').fill('');
  await postFilter.selectOption('pending');
  assert.equal(await page.locator('.table-row').count(),5);
  await postFilter.selectOption('2k');
  assert.equal(await page.locator('.table-row').count(),3);
  assert.match(await page.locator('.table-row').allInnerTexts().then(rows=>rows.join(' ')),/1920.*1438/);
  await postFilter.selectOption('all');
  await page.getByRole('button',{name:'编辑字幕',exact:true}).and(page.locator('button:enabled')).last().click();
  await page.getByRole('heading',{name:'换牌桌 · 编辑字幕'}).waitFor();
  await page.keyboard.press('Escape');
  await page.evaluate(()=>{window.__postRuns = [{id:'local-run', status:'running',count:3,started_at:1,
    progress:{done:1,failed:0,total:3,current:'换牌桌'}, message:'正在处理第 2/3 条：换牌桌（已完成 1，失败 0）'}];});
  await page.getByText('正在处理第 2/3 条：换牌桌（已完成 1，失败 0）').waitFor();
  assert.equal(await page.getByLabel('后期批次进度').getAttribute('value'),'1');
  await page.evaluate(()=>{window.__postRuns[0].message='已处理第 2/3 条：换牌桌（已完成 2，失败 0）';window.__postRuns[0].progress.done=2;});
  await page.getByText('已处理第 2/3 条：换牌桌（已完成 2，失败 0）').waitFor();
  assert.equal(await page.getByLabel('后期批次进度').getAttribute('value'),'2');
  await page.evaluate(()=>{
    delete window.__postRuns;
    window.__postRows.push({...window.__postRows[5],id:'post:test:failed',source_id:'ready2k',source_path:'WINK_ABC.mp4',
      status:'failed',captions:false,asr_blocked:true,asr_task_id:'old-id',source_sha256:'sha-original'});
  });
  await page.getByRole('button',{name:'查看失败记录（1）'}).click();
  await page.getByRole('button',{name:'测试识别连接'}).click();
  await page.getByText('已连接 · 系统代理 · 0.1 秒').waitFor();
  await page.getByRole('button',{name:'导入字幕',exact:true}).click();
  await page.locator('input[accept=".srt"]').setInputFiles({name:'checked.srt',mimeType:'text/plain',
    buffer:Buffer.from('1\n00:00:00,000 --> 00:00:01,000\n核对字幕\n')});
  await page.waitForFunction(()=>document.querySelector('.srt-editor')?.value.includes('核对字幕'));
  await page.getByRole('button',{name:'本地检查时间轴与排版'}).click();
  await page.getByText('共 1 条，0 条排版问题').waitFor();
  await page.keyboard.press('Escape');
  const retryCalls=()=>page.evaluate(()=>window.__calls.filter(c=>c[0]==='workbench_retry_asr'));
  await page.getByRole('button',{name:'重新识别本条'}).click();
  await page.getByRole('button',{name:'取消',exact:true}).last().click();
  assert.deepEqual(await retryCalls(),[]);
  await page.getByRole('button',{name:'重新识别本条'}).click();
  await page.getByRole('button',{name:'已核对，确认重新识别'}).click();
  assert.deepEqual(await retryCalls(),[['workbench_retry_asr','post:test:failed','old-id','sha-original']]);
  console.log('PASS: ASR probe, SRT import and explicit single-item retry');
  await page.evaluate(()=>{delete window.__postRows; delete window.__postRuns;});
  await page.getByRole('button',{name:'原片库',exact:true}).click();
  await page.getByRole('button',{name:'刷新总览'}).click();
  console.log('PASS: 2K batch selection excludes low resolution and completed versions, searches scene files, clears submitted IDs');
  const qcStart = await page.evaluate(() => window.__calls.length);
  await page.evaluate(()=>{
    const base={project_id:'scene-review',project_name:'预审茶楼',available:true,status:'downloaded',model:'wan3.0-video',width:1920,height:1438};
    window.__rawProjects=[{id:base.project_id,name:base.project_name,batch_name:'预审批次'}];
    window.__postRows=[{...base,id:'old-raw',kind:'generation',has_children:true},
      {...base,id:'latest-raw',kind:'upscale',width:1480,height:1108,path:'Wink.mp4',parent_id:'old-raw',qc_status:'approved',ai_triage:'ai_suggest_repair'}];
  });
  await page.getByRole('button',{name:'刷新总览'}).click();
  const rawProject=page.getByLabel('素材项目筛选');
  await page.getByLabel('显示旧版剧集历史').uncheck();
  await rawProject.selectOption('batch:预审批次');
  const leafToggle=page.getByLabel('仅显示每条最新终版（隐藏已替代父版本）');
  assert.ok(await leafToggle.isChecked());
  assert.equal(await page.locator('.media-card').count(),1);
  await leafToggle.uncheck();
  assert.equal(await page.locator('.media-card').count(),2);
  await rawProject.selectOption('scene-review');
  await page.getByLabel('素材状态筛选').selectOption({label:'高清 / 2K 超清'});
  assert.equal(await page.locator('.media-card').count(),1);
  await page.getByRole('button',{name:'全选当前筛选结果',exact:true}).click();
  await page.getByRole('button',{name:'批量导出待超清包（去 Wink）'}).click();
  await page.getByText(/已导出 1 条至 Wink 输入/).waitFor();
  assert.deepEqual(await page.evaluate(()=>window.__calls.filter(c=>c[0]==='qc_batch_export_for_upscale').at(-1)[1]),['latest-raw']);
  await page.getByLabel('素材状态筛选').selectOption('ai_suggest_repair');
  await page.locator('.media-card').getByText('质检已通过',{exact:true}).waitFor();
  await page.getByRole('button',{name:'全选当前筛选结果',exact:true}).click();
  await page.getByRole('button',{name:'对所选 1 条运行批量 AI 预审'}).click();
  await page.getByRole('dialog').getByText(/将对其中 1 条未缓存原片调用阿里云 ASR/).waitFor();
  assert.equal(await page.evaluate(()=>window.__calls.filter(c=>c[0]==='qc_batch_triage_start').length),0);
  await page.getByRole('button',{name:'取消',exact:true}).click();
  await page.getByRole('button',{name:'对所选 1 条运行批量 AI 预审'}).click();
  await page.getByRole('button',{name:'确认并开始预审'}).click();
  await page.getByText(/预审完成 · 1\/1/).waitFor();
  assert.deepEqual(await page.evaluate(()=>window.__calls.filter(c=>c[0]==='qc_batch_triage_start').at(-1)),
    ['qc_batch_triage_start',['latest-raw'],true,true,'review-only']);
  await rawProject.selectOption('all');
  await page.getByLabel('素材状态筛选').selectOption('all');
  await page.getByRole('button', {name:'导入外部原片做质检'}).click();
  const qc = page.getByRole('dialog');
  await qc.getByRole('heading', {name:'逐句复核台账'}).waitFor();
  await qc.getByText(/请先将上方整体质检设为「已通过」并保存.*原片库点击「送后期」/).waitFor();
  await qc.getByRole('button', {name:'接头 3.00 秒'}).click();
  await qc.getByText('2.50 秒',{exact:true}).waitFor();
  await qc.getByRole('button', {name:'新增一句'}).click();
  await qc.getByLabel('选定台词',{exact:true}).fill('听他说');
  await qc.getByLabel('逐句结论').selectOption('repair_audio');
  assert.equal(await qc.getByLabel('克隆参考音').inputValue(),'window');
  await qc.getByLabel('关联制作单').selectOption('test-scene');
  await qc.getByLabel('应说人',{exact:true}).fill('甲');
  assert.equal(await qc.getByLabel('克隆参考音').inputValue(),'a_audio');
  assert.equal(await qc.getByLabel('修音模型').inputValue(),'indextts2');
  assert.equal(await qc.getByLabel('原生语速').inputValue(),'1.2');
  await qc.getByLabel('整体质检').selectOption('approved');
  await qc.getByText(/请先保存质检更改/).waitFor();
  await qc.getByRole('button', {name:'保存质检台账'}).click();
  await qc.getByRole('button', {name:'立即前往后期'}).waitFor();
  await qc.getByRole('button', {name:'新增一句'}).click();
  await qc.getByLabel('选定台词',{exact:true}).nth(1).fill('好好听');
  await qc.getByLabel('应说人',{exact:true}).nth(1).fill('乙');
  await qc.getByLabel('逐句结论').nth(1).selectOption('repair_audio');
  await qc.getByRole('button', {name:'保存质检台账'}).click();
  await qc.getByRole('button', {name:'全选需修音句'}).click();
  await qc.getByRole('button', {name:'查询本批修音总报价'}).click();
  await qc.getByText('共 2 句，合计 0.6 积分').waitFor();
  const bill=await page.evaluate(()=>window.__calls.find(c=>c[0]==='repair_audio_batch_quote'));
  assert.deepEqual(bill[2].map(i=>[i.ref_source.slot,i.model,i.speed,i.emotion]),[['a_audio','indextts2',1.2,''],['b_audio','indextts2',1.2,'']]);
  assert.ok(!(await page.evaluate(()=>window.__calls.some(c=>c[0]==='repair_audio_batch_apply'))));
  await qc.getByRole('button',{name:'确认 0.6 积分并一键链式修音'}).click();
  await qc.getByText('合并修音 · 与上方父版本对比').waitFor();
  const rawWarning = qc.getByText('当前尚未回填超清版，直接加入将送原片；建议先走 Wink 超清再进后期');
  await rawWarning.waitFor();
  await qc.getByRole('button',{name:'加入后期清单（累加不覆盖）'}).click();
  await qc.getByRole('button', {name:'查询精确 IndexTTS 报价'}).click();
  await qc.getByText('本句报价 0.3 积分').waitFor();
  const beforeApproval = await page.evaluate(n => window.__calls.slice(n).map(c => c[0]), qcStart);
  assert.equal(beforeApproval.filter(n => n === 'repair_audio_quote').length, 1);
  assert.ok(!beforeApproval.some(n => ['repair_audio_apply','qc_transcribe','workbench_start_post'].includes(n)));
  assert.deepEqual(await page.evaluate(()=>window.__calls.find(c=>c[0]==='repair_audio_quote').slice(-4)),
    [{kind:'sheet',slot:'a_audio'},'','indextts2',1.2]);
  for(const change of [()=>qc.getByLabel('原生语速').fill('1.25'),()=>qc.getByLabel('修音模型').selectOption('indextts2.5')]){
    await change();
    assert.equal(await qc.getByRole('button',{name:'确认 0.3 积分并执行修音'}).count(),0);
    await qc.getByRole('button',{name:'查询精确 IndexTTS 报价'}).click();
    await qc.getByText('本句报价 0.3 积分').waitFor();
  }
  await qc.getByLabel('情绪（选填）').fill('冷静');
  assert.equal(await qc.getByRole('button', {name:'确认 0.3 积分并执行修音'}).count(), 0);
  await qc.getByRole('button', {name:'查询精确 IndexTTS 报价'}).click();
  await qc.getByRole('button', {name:'确认 0.3 积分并执行修音'}).click();
  await qc.getByText('外部原片 · 局部修音 · 与上方父版本对比').waitFor();
  await qc.getByRole('button', {name:'识别当前原片并核对台词'}).click();
  await qc.locator('ins').filter({hasText:/^我$/}).waitFor();
  await qc.getByRole('button', {name:'打开新版本复核'}).click();
  await qc.getByRole('button', {name:'① 打开原片去 Wink 超清'}).click();
  assert.deepEqual(await page.evaluate(()=>window.__calls.filter(c=>c[0]==='workbench_reveal').at(-1)), ['workbench_reveal','qc-repair',true]);
  await qc.getByRole('button', {name:'② 回填高清版'}).click();
  await qc.getByText('外部原片 · 超清 · 与上方父版本对比').waitFor();
  assert.equal(await rawWarning.count(),0);
  await qc.getByRole('button', {name:'加入后期清单（累加不覆盖）'}).click();
  await qc.getByText('已加入后期清单',{exact:true}).waitFor();
  await qc.getByRole('button', {name:'立即前往后期'}).click();
  assert.equal(await page.locator('.post-table input:checked').count(),2);
  await page.getByRole('button',{name:'原片库',exact:true}).click();
  await page.getByRole('button',{name:'从文件夹批量回填 2K 超清'}).click();
  const report = page.getByRole('dialog',{name:'Wink 批量回填结果'});
  await report.getByText('成功 1 条 · 跳过 1 条 · 失败 1 条 · 未匹配 1 个').waitFor();
  assert.equal(await report.getByRole('listitem').count(),4);
  await report.getByRole('button',{name:'将本次成功回填的 1 条全部加入后期清单'}).click();
  await page.getByRole('button',{name:'后期制作',exact:true}).click();
  assert.equal(await page.locator('.post-table input:checked').count(),3);
  const qcCalls = await page.evaluate(n => window.__calls.slice(n), qcStart);
  assert.deepEqual(qcCalls.filter(c => c[0] === 'repair_audio_apply'), [['repair_audio_apply','qc-quote',0.3]]);
  assert.equal(qcCalls.filter(c => c[0] === 'qc_transcribe').length, 1);
  assert.equal(qcCalls.filter(c => c[0] === 'workbench_start_post').length, 0);
  assert.deepEqual(errors, []);
  console.log('PASS: external QC, frame offsets, manual ASR, quote invalidation, explicit repair approval and Wink handoff');
  // Start with the default H3 form, then resume a saved Wan batch from My Tasks.
  await page.goto('about:blank');
  await page.evaluate(initializeBackend);
  await page.evaluate(()=>{
    const job = {id:'wan-unknown', batch_id:'wan-batch', part:1, part_count:1,
      model:'wan3.0-video', provider:'wan', group_number:1, source_project_name:'万相文生视频',
      duration:5, resolution:'480P', ratio:'adaptive', prompt:'夜色', submit_id:'local-only',
      task_status:'requires_manual_review', phase:'attention'};
    window.__videoJobs=[job];
    window.__tasksOverride=[{...job, job_id:job.id, project_id:'wan-text', project_name:'万相文生视频',
      status:job.task_status, queue_phase:job.phase, category:'attention', status_label:'需处理',
      provider_label:'万相 3.0', submitted:true, available:false}];
  });
  await page.setContent(fs.readFileSync(path.join(validation,'workbench.html'),'utf8'));
  await page.getByRole('button',{name:'我的任务',exact:true}).click();
  const wanTask = page.locator('.task-row').filter({hasText:'local-only'});
  await wanTask.getByText('文生视频',{exact:true}).waitFor();
  assert.doesNotMatch(await wanTask.innerText(), /第\s*0?1\s*组|参考图/);
  await wanTask.getByRole('button',{name:'查看详情'}).click();
  assert.doesNotMatch(await page.getByRole('dialog').innerText(), /第\s*0?1\s*组|Context-IR/);
  await page.keyboard.press('Escape');
  await wanTask.getByRole('button',{name:'继续本批'}).click();
  await page.getByText('填写画面描述 → 核对人民币费用 → 确认生成',{exact:true}).waitFor();
  assert.equal(await page.getByRole('button',{name:'继续原任务（不重新生成）'}).count(),0);
  assert.deepEqual(errors, []);
  console.log('PASS: resuming an unconfirmed Wan submission shows text-video instructions without a retry button');
  await browser.close();
})().catch(async (e) => {
  console.error(e);
  if (global.testPage)
    await global.testPage.screenshot({
      path: path.resolve(__dirname, "../../validation/ui-failure.png"),
    });
  process.exit(1);
});
