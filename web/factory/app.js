"use strict";
const $=id=>document.getElementById(id);
const names={core:"コア基盤",agent_bridge:"Agent Bridge",worktree_manager:"Worktree Manager",worker_launcher:"Worker Launcher",docker_backend:"Docker Backend",nightly_scheduler:"Nightly Scheduler",multimedia_manager:"Multimedia Manager",release_manager:"Release Manager",deployment_manager:"Deployment Manager",infrastructure_manager:"Infrastructure Manager",operations_manager:"Operations Manager",control_center:"Control Center"};
const descriptions={core:"共通処理・モジュール管理",agent_bridge:"Claude Code・Codexのレビュー連携",worktree_manager:"機能単位の並列開発とブランチ管理",worker_launcher:"ワーカー起動・停止・監視",docker_backend:"分離されたDocker実行環境",nightly_scheduler:"夜間開発と朝のレポート",multimedia_manager:"絵・音・3Dモデルの生成と取り込み",release_manager:"モバイルアプリのリリース管理",deployment_manager:"ステージングへのデプロイ",infrastructure_manager:"IaCの差分確認・承認",operations_manager:"UptimeRobot・障害候補",control_center:"閲覧・構成計画ダッシュボード"};
const labels={pending:"待機",not_started:"未着手",provisioning:"準備中",running:"実行記録あり",blocked:"保留",submitted:"レビュー待ち",accepted:"受入済み",provision_failed:"準備失敗",design_approval_required:"設計承認待ち",finished:"終了",interrupted:"中断",recovery_required:"復旧確認待ち",failed:"失敗",starting:"起動中",draft:"未承認",approved:"承認済み",review_pending:"素材レビュー待ち",requested:"制作準備",awaiting_generation:"生成待ち",generating:"生成中",ingesting:"取り込み中",deferred:"延期",rejected:"却下",ok:"正常",alert:"異常",unknown:"不明",verified:"確認済み",released:"公開済み",withdrawn:"取り下げ",planned:"差分承認待ち",applied_unverified:"適用・未確認",workflow_succeeded:"ワークフロー成功",workflow_failed:"ワークフロー失敗"};
const good=new Set(["accepted","ok","verified","released","production_verified","staging_verified","workflow_succeeded"]);
const bad=new Set(["alert","failed","workflow_failed","build_failed","provision_failed","recovery_required","cli_failed"]);
const warn=new Set(["blocked","submitted","review_pending","design_approval_required","unknown","draft","planned","applied_unverified","interrupted"]);
let snapshot=null, catalogData=null, selection=new Set(), readyPlan=null, active="dashboard", planVersion=0;
function make(tag,text,cls){const el=document.createElement(tag);if(text!==undefined)el.textContent=text;if(cls)el.className=cls;return el}
function pill(status){return make("span",labels[status]??status,"tag "+(good.has(status)?"good":bad.has(status)?"bad":warn.has(status)?"warn":status==="running"?"info":""))}
function date(ts){return ts===null?"未記録":new Date(ts*1000).toLocaleString("ja-JP")}
function error(id,message){const el=$(id);el.textContent=message;el.hidden=!message}
async function request(path,options){const r=await fetch(path,{cache:"no-store",...options});if(!r.ok)throw new Error("取得または検証に失敗しました ("+r.status+")");return r.json()}
function show(view){active=view;$("dashboard").hidden=view!=="dashboard";$("modules").hidden=view!=="modules";$("refresh").hidden=view!=="dashboard";$("page-title").textContent=view==="dashboard"?"運用ダッシュボード":"モジュール構成";document.querySelectorAll(".nav").forEach(x=>{x.classList.toggle("active",x.dataset.view===view);if(x.dataset.view===view)x.setAttribute("aria-current","page");else x.removeAttribute("aria-current")});if(view==="modules"&&!catalogData)loadCatalog()}
document.querySelectorAll(".nav").forEach(x=>x.addEventListener("click",()=>show(x.dataset.view)));
document.querySelector(".brand").addEventListener("click",()=>show("dashboard"));
function renderDashboard(){
  if(!snapshot)return;const data=snapshot.summary;
  $("updated").textContent="取得 "+date(snapshot.observed_at);
  $("metric-sources").textContent=data.sources_available+" / "+data.sources_configured;
  const taskAvailable=snapshot.sources.some(s=>s.kind==="tasks"&&s.status==="available");
  const opsAvailable=snapshot.sources.some(s=>s.kind==="operations"&&s.status==="available");
  $("metric-tasks").textContent=taskAvailable?Object.values(data.tasks).reduce((a,b)=>a+b,0):"—";
  $("metric-task-detail").textContent=taskAvailable?"受入済 "+(data.tasks.accepted||0)+" / レビュー待ち "+(data.tasks.submitted||0):"開発状態未接続";
  $("metric-review").textContent=data.sources_available?data.approval_candidates:"—";
  $("metric-ops").textContent=opsAvailable?data.operations.alert||0:"—";
  $("metric-ops-detail").textContent=opsAvailable?"正常 "+(data.operations.ok||0)+" / 不明 "+(data.operations.unknown||0):"監視状態未接続";
  const dest=$("sources");dest.replaceChildren();const filter=$("source-filter").value, sources=snapshot.sources.filter(s=>filter==="all"||s.kind===filter);
  if(!sources.length){dest.append(make("div",snapshot.sources.length?"選択した種別は設定されていません。":"データソースが未設定です。管理用設定ファイルに既存の状態ファイルを登録してください。","empty"));return}
  for(const s of sources){
    const box=make("article",undefined,"source"), head=make("div",undefined,"source-header"), title=make("div");
    title.append(make("h3",s.label+" · "+s.id),make("p",s.status==="available"?"記録更新 "+date(s.updated_at):"ファイルを参照できません"));
    head.append(title,make("span",s.status==="available"?"記録あり":"未接続",s.status==="available"?"tag good":"tag warn"));box.append(head);
    if(s.rows.length){const wrap=make("div",undefined,"table-wrap"),table=make("table"),thead=make("thead"),tr=make("tr");for(const h of ["ID","状態","詳細","確認"])tr.append(make("th",h));thead.append(tr);table.append(thead);const tbody=make("tbody");for(const r of s.rows){const tr=make("tr"),st=make("td"),approve=make("td");st.append(pill(r.status));if(r.approval)approve.append(make("span","確認候補","tag warn"));else approve.textContent="—";tr.append(make("td",r.id),st,make("td",r.detail),approve);tbody.append(tr)}table.append(tbody);wrap.append(table);box.append(wrap)}
    else box.append(make("div",s.status==="available"?"表示する記録がありません。":"設定、ファイル権限、状態スキーマを確認してください。","empty"));
    dest.append(box);
  }
}
async function refresh(){const btn=$("refresh");btn.disabled=true;try{snapshot=await request("/api/dashboard");error("dashboard-error","");renderDashboard()}catch(e){snapshot=null;error("dashboard-error","最新の記録を取得できません。");$("sources").replaceChildren();for(const k of ["sources","tasks","review","ops"]) $("metric-"+k).textContent="—";$("metric-task-detail").textContent="状態未取得";$("metric-ops-detail").textContent="状態未取得";$("updated").textContent="取得失敗"}finally{btn.disabled=false}}
$("refresh").addEventListener("click",refresh);$("source-filter").addEventListener("change",renderDashboard);
function invalidate(){planVersion++;readyPlan=null;$("download").disabled=true;$("plan-list").replaceChildren();$("plan-info").textContent="構成を確認すると依存モジュールが表示されます。";error("module-error","")}
function renderModules(){const list=$("module-list");list.replaceChildren();for(const [id,m] of Object.entries(catalogData.modules)){const card=make("label",undefined,"module"),head=make("div",undefined,"module-head"),check=make("input");check.type="checkbox";check.checked=id==="core"||selection.has(id);check.disabled=id==="core";check.addEventListener("change",()=>{if(check.checked)selection.add(id);else selection.delete(id);$("profile").value="custom";invalidate()});head.append(check,make("span",names[id]??id));card.append(head,make("p",descriptions[id]??m.description),make("span",m.requires.length?"依存: "+m.requires.map(k=>names[k]??k).join(", "):"必須コア","deps"));if(m.requirements.length)card.append(make("span",m.requirements.join(" · "),"deps"));list.append(card)}}
async function loadCatalog(){try{catalogData=await request("/api/catalog");const sel=$("profile");sel.replaceChildren();for(const name of Object.keys(catalogData.profiles)){const option=make("option",name);option.value=name;sel.append(option)}const option=make("option","カスタム");option.value="custom";sel.append(option);sel.value="minimal";renderModules()}catch(e){error("module-error",e.message)}}
$("profile").addEventListener("change",()=>{if($("profile").value!=="custom"){selection=new Set(catalogData.profiles[$("profile").value]);renderModules();invalidate()}});
$("resolve").addEventListener("click",async()=>{if(!catalogData)return;const btn=$("resolve"),version=++planVersion;btn.disabled=true;$("download").disabled=true;readyPlan=null;try{const result=await request("/api/plan",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({schema:1,modules:[...selection],disabled:[]})});if(version!==planVersion)return;readyPlan=result;$("plan-info").textContent=result.enabled.length+" モジュール / "+result.file_count+" ファイル";const dest=$("plan-list");dest.replaceChildren();for(const id of result.enabled){const item=make("div",undefined,"plan-item");item.append(make("span",names[id]??id));if(result.added_dependencies.includes(id))item.append(make("span","必須","tag info"));dest.append(item)}$("download").disabled=false;error("module-error","")}catch(e){if(version===planVersion)error("module-error",e.message)}finally{btn.disabled=false}});
$("download").addEventListener("click",()=>{if(!readyPlan)return;const url=URL.createObjectURL(new Blob([JSON.stringify(readyPlan.config,null,2)+"\n"],{type:"application/json"}));const a=make("a");a.href=url;a.download="factory.yaml";a.click();setTimeout(()=>URL.revokeObjectURL(url),1000)});
refresh();
