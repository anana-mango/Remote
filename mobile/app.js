"use strict";
const $ = id => document.getElementById(id);
const feed = $("feed"), text = $("text"), catalog = $("catalog");
let socket, state, access, vapid, subscribed = false, ready = false;
const photoLimit = 6;
let pending = null, photos = [], timer, reconnect, wait = 1000;
let loading = false, photoVersion = 0, uncertain = false, composing = false;

function storage(area, key, value) {
  try {
    const store = window[area];
    if (value === undefined) return store.getItem(key);
    if (value === null) store.removeItem(key);
    else store.setItem(key, value);
    return true;
  } catch { return false; }
}
access = storage("localStorage","access");

function placeNotice() {
  const target = $("desk").hidden ? "join" : state?.request ? "requestNotice" : "notice";
  if (target === "join") $("join").after($("toast"));
  else $(target).append($("toast"));
}
function toast(message) {
  clearTimeout(timer);
  placeNotice();
  $("toast").textContent = message;
  $("toast").hidden = false;
  timer = setTimeout(() => { $("toast").hidden = true; }, 4900);
}
function status(message, online = false) {
  $("signal").textContent = message;
  $("signal").classList.toggle("on", online);
}

// One tab and one server selection only. Never replay a draft after reconnect.
const draftKey = "codex.mobile.draft";
const imageKey = draftKey+".image";
const lifetime = 30 * 60 * 1000;
let expiry, storedUntil = 0, cachedPhoto = null;
function forget() {
  clearTimeout(expiry);
  storedUntil = 0;
  cachedPhoto = null;
  storage("sessionStorage",draftKey,null);
  storage("sessionStorage",imageKey,null);
}
function expireAt(until) {
  storedUntil = until;
  expiry = setTimeout(() => { forget(); hint(); }, until-Date.now());
}
function hint() {
  $("hint").textContent = uncertain && !pending ? "전송 결과를 PC에서 확인하세요" :
    storedUntil ? "초안 보관 · 이 탭에서 최대 30분" : "PC에서 허용한 프로젝트 · 최근 대화";
}
function remember() {
  if (!state?.selected || (!text.value && !photos.length)) return forget();
  clearTimeout(expiry);
  const data = {thread:state.selected,epoch:state.epoch,until:Date.now()+lifetime,
    text:text.value,count:photos.length,uncertain,selection:stagedModel};
  // The array is replaced on edits. Keep JPEG data out of the keystroke path.
  if ((cachedPhoto === photos || storage("sessionStorage",imageKey,photos.length ? JSON.stringify(photos) : null))
      && storage("sessionStorage",draftKey,JSON.stringify(data))) {
    cachedPhoto = photos;
    expireAt(data.until);
  } else {
    forget();
    toast("초안을 저장할 공간이 없습니다. 새로고침하면 내용이 사라집니다.");
  }
}
function fitText() {
  text.style.height = "auto";
  text.style.height = text.scrollHeight + "px";
}
function showPhotos(values) {
  photos = values;
  $("preview").hidden = !photos.length;
  $("size").textContent = photos.length ? "사진\n"+photos.length+"/"+photoLimit : "";
  $("photos").replaceChildren();
  photos.forEach((url,i) => {
    const card = document.createElement("div"), inspect = document.createElement("button");
    const thumb = document.createElement("img"), number = document.createElement("span");
    const remove = document.createElement("button"), name = "사진 "+(i+1);
    card.className = "photo-card";
    inspect.className = "inspect";
    inspect.setAttribute("aria-label",name+" 크게 보기");
    thumb.alt = "";
    thumb.src = url;
    number.textContent = i+1;
    if (!i) { thumb.id = "thumb"; remove.id = "remove"; }
    inspect.append(thumb,number);
    inspect.onclick = () => reader?.previewPhoto(url, name+" / "+photos.length,inspect);
    remove.textContent = "×";
    remove.setAttribute("aria-label",name+" 삭제");
    remove.className = "remove-photo";
    remove.onclick = () => {
      if (loading || pending) return;
      showPhotos(photos.filter((_,index)=>index!==i));
      if (!photos.length && !text.value) uncertain = false;
      remember();
      buttons();
      const next = $("photos").children[Math.min(i,photos.length-1)];
      (next?.lastElementChild || $("attach")).focus({preventScroll:true});
    };
    card.append(inspect,remove);
    $("photos").append(card);
  });
}
function clearDraft() {
  photoVersion++;
  loading = uncertain = composing = false;
  text.value = $("file").value = "";
  showPhotos([]);
  forget();
  fitText();
}
function restore() {
  let draft, values;
  try {
    draft = JSON.parse(storage("sessionStorage",draftKey));
    const stored = storage("sessionStorage",imageKey);
    values = draft?.hasPhoto ? [stored] : draft?.count ? JSON.parse(stored) : [];
  } catch { return forget(); }
  if (!state.selected || draft?.thread !== state.selected || draft.epoch !== state.epoch ||
      !(Date.now() < draft.until) || typeof draft.text !== "string" || draft.text.length > 8000 ||
      !Array.isArray(values) || values.length !== (draft.count ?? Number(!!draft.hasPhoto)) ||
      values.length>photoLimit || values.some(v=>typeof v!=="string" || !v.startsWith("data:image/jpeg;base64,")))
    return forget();
  text.value = draft.text;
  cachedPhoto = draft.hasPhoto ? null : values;
  showPhotos(values);
  if (draft.selection && !state.turn && !state.readOnly &&
      state.modelOptions?.some(m=>m.model===draft.selection.model && m.efforts.includes(draft.selection.effort)))
    stagedModel = {model:draft.selection.model,effort:draft.selection.effort};
  uncertain = !!draft.uncertain;
  expireAt(draft.until);
  toast(uncertain ? "전송 결과가 불확실합니다. PC에서 확인하세요." : "이 탭에서 작성하던 초안을 복구했습니다.");
}

// Remember only the display preference on this device, never the session name.
const toolsKey = "codex.mobile.toolsOpen";
let toolsOpen = storage("localStorage",toolsKey)==="1";
let shortOpen = false;
function syncTools() {
  const compact = document.body.classList.contains("compact");
  const available = !!state?.selected && !state.request;
  const expanded = !state?.request && (!state?.selected || (compact ? shortOpen : toolsOpen));
  const toggle = $("toggleTools");
  $("sessionTools").hidden = !expanded;
  $("toolCue").hidden = !available;
  $("toolAction").textContent = expanded ? "접기" : "설정";
  toggle.disabled = !available;
  toggle.setAttribute("aria-expanded",String(expanded));
  toggle.title = available ? "프로젝트·세션·모델 "+(expanded ? "접기" : "펼치기") : "";
}
$("toggleTools").onclick = () => {
  if (!state?.selected || state.request) return;
  toolsOpen = shortOpen = $("sessionTools").hidden;
  storage("localStorage",toolsKey,toolsOpen ? "1" : "0");
  // A preview selection must not leave an invisible, locked composer behind.
  const current = state.sessions.find(t=>t.id===state.selected);
  if (!toolsOpen && current && $("session").value!==current.id) {
    $("project").value = String(current.project);
    sessions(current.id);
  } else buttons();
};
function viewport() {
  const view = window.visualViewport;
  const normal = view && Math.abs(view.scale - 1) < .02;
  const height = normal ? Math.round(view.height) : window.innerHeight;
  document.body.style.setProperty("--screen",height+"px");
  document.body.style.setProperty("--top",(normal ? view.offsetTop : 0)+"px");
  const compact = !!state?.selected && height <= 560;
  if (compact!==document.body.classList.contains("compact")) {
    shortOpen = false;
    document.body.classList.toggle("compact",compact);
    syncTools();
  }
  fitText();
}
window.addEventListener("resize",viewport);
window.visualViewport?.addEventListener("resize",viewport);
window.visualViewport?.addEventListener("scroll",viewport);

function send(op,data={}) {
  if (!state || !ready || socket?.readyState !== 1 || pending) return toast("연결 상태를 확인하세요.");
  if (["send","answer"].includes(op) && $("session").value !== state.selected)
    return toast("선택한 세션을 먼저 열어 주세요.");
  const request = crypto.randomUUID();
  const packet = {op,request,epoch:state.epoch,thread:state.selected,turn:state.turn,...data};
  if (op === "send") {
    if (uncertain && !confirm("이전 전송 결과를 확인하지 못했습니다. 중복될 수 있습니다. 전송할까요?")) return;
    uncertain = true;
    remember();
  }
  pending = {op,request};
  buttons();
  socket.send(JSON.stringify(packet));
}

const effortNames = {none:"없음",minimal:"최소",low:"낮음",medium:"보통",high:"높음",xhigh:"매우 높음",ultra:"최고"};
const effortName = v => Object.hasOwn(effortNames,v) ? effortNames[v] : v || "미확인";
const modelDialog = $("modelDialog");
const displayModel = value => value?.startsWith("gpt-") ? value.replace(/^gpt-/,"GPT-") : value || "모델 미확인";

let stagedModel = null;
function showEfforts(prefer) {
  const option = state.modelOptions.find(m=>m.model===$("modelSelect").value);
  const select = $("effortSelect");
  select.replaceChildren();
  if (option) {
    for (const effort of option.efforts)
      select.add(new Option(effortName(effort)+" ("+effort+")",effort));
    if (option.efforts.includes(prefer)) select.value = prefer;
    else if (option.default) select.value = option.default;
    else select.selectedIndex = -1;
  }
  $("stageModel").disabled = !select.value;
}
function setupPicker() {
  const current = stagedModel || state.settings || {};
  const select = $("modelSelect");
  select.replaceChildren(new Option("모델을 선택하세요",""));
  for (const m of state.modelOptions)
    select.add(new Option(displayModel(m.model)+(m.images ? "" : " · 텍스트 전용"),m.model));
  if (state.modelOptions.some(m=>m.model===current.model)) select.value = current.model;
  showEfforts(current.effort);
  $("modelFields").hidden = false;
  $("loadModels").hidden = true;
}
function clearPicker() {
  $("modelSelect").replaceChildren();
  $("effortSelect").replaceChildren();
  $("modelFields").hidden = true;
  $("loadModels").hidden = false;
}
$("loadModels").onclick = () => send("models");
$("modelSelect").onchange = () => showEfforts(null);
$("effortSelect").onchange = () => { $("stageModel").disabled = !$("effortSelect").value; };
$("stageModel").onclick = () => {
  if (!state?.online || state.turn || state.request || state.readOnly || pending ||
      state.selected!==$("session").value || !$("effortSelect").value) return;
  stagedModel = {model:$("modelSelect").value,effort:$("effortSelect").value};
  modelDialog.close();
  remember();
  buttons();
};
$("inheritModel").onclick = () => {
  stagedModel = null;
  modelDialog.close();
  remember();
  buttons();
};
function modelFor(row) {
  const selected = state.selected === row.id;
  const info = (selected && (state.settings?.model || state.settings?.effort) ? state.settings : row.settings) || {};
  const routed = selected && state.turn ? state.routedModel : null;
  const source = routed ? "실행 모델" : !selected || state.readOnly || info.source==="record" ? "최근 기록" : "세션 설정";
  return {selected,info,routed,source};
}
function renderModel() {
  const row = state.sessions.find(t=>t.id===$("session").value);
  $("modelInfo").hidden = !row;
  if (!row) { modelDialog.close(); return; }
  const {selected,info,routed,source} = modelFor(row);
  const next = selected && !state.turn && stagedModel;
  $("modelInfo").classList.toggle("staged",!!next);
  $("modelSource").textContent = next ? "다음 지시" : source;
  $("modelLabel").textContent = displayModel(next?.model || routed || info.model);
  $("effortLabel").textContent = "추론 "+effortName(next?.effort || info.effort);
  if (!modelDialog.open) return;
  const allowed = selected && !state.turn && !state.readOnly && !state.request && ready &&
    state.online && Array.isArray(state.modelOptions);
  $("modelPicker").hidden = !allowed;
  $("loadModels").disabled = !!pending;
  $("loadModels").textContent = pending?.op==="models" ? "모델 확인 중…" : "모델 및 추론 강도 선택";
  if (allowed && next && $("modelFields").hidden && !pending) setupPicker();
  $("modelThread").textContent = state.projects[row.project]+" · "+row.title;
  const fields = $("modelDetails");
  fields.replaceChildren();
  function add(name,value) {
    const dt = document.createElement("dt"), dd = document.createElement("dd");
    dt.textContent = name;
    dd.textContent = value || "미확인";
    fields.append(dt,dd);
  }
  add(info.source==="record" || row.history ? "기록된 모델" : "설정 모델",info.model);
  add("추론 강도",info.effort ? effortName(info.effort)+" ("+info.effort+")" : "");
  if (routed) add("실행 모델",routed);
  if (next) add("다음 지시",next.model+" · "+effortName(next.effort));
  $("modelHelp").textContent = row.history ? "이전 폴더의 읽기 전용 세션입니다. 저장된 설정만 표시합니다." :
    !selected ? "이 세션에 마지막으로 기록된 값입니다. 세션을 열면 서버 설정을 확인합니다." :
    !state.online ? "연결이 끊겼습니다. 마지막으로 확인한 설정입니다." :
    state.turn ? (routed ? "서버가 이번 작업에 다른 모델을 배정했습니다. " : "")+
      "작업 중에는 모델과 추론 강도를 바꿀 수 없습니다." :
    info.source==="record" ? "PC에 마지막으로 기록된 값입니다. 아직 적용되지 않은 PC 화면의 선택은 다를 수 있습니다." :
    "모델을 따로 선택하지 않으면 현재 세션 설정을 사용합니다.";
}
$("modelInfo").onclick = () => { clearPicker(); modelDialog.showModal(); renderModel(); };
$("closeModel").onclick = () => modelDialog.close();

function buttons() {
  const enabled = !!state && ready && socket?.readyState === 1 && !pending;
  const same = state?.selected && state.selected === $("session").value;
  const locked = !enabled || !!state?.request || loading;
  for (const el of document.querySelectorAll("nav button,nav select,#entries button,#reloadList"))
    el.disabled = locked;
  $("open").disabled = locked || !$("session").value;
  $("new").disabled = locked || !$("project").value;
  for (const el of document.querySelectorAll("#choices button"))
    el.disabled = !enabled || !same || !state?.online;
  $("alerts").disabled = $("leave").disabled = $("unlink").disabled = !enabled;
  $("browse").disabled = !state;
  $("browse").textContent = state?.request ? "대상 확인" : "전체 목록";
  $("attach").disabled = locked || !same;
  for (const remove of document.querySelectorAll(".remove-photo")) remove.disabled = locked;
  text.readOnly = !!pending || !same;
  $("send").disabled = locked || !same || !state?.online || composing || (!photos.length && !text.value.trim());
  $("send").textContent = pending?.op === "send" ? "전송 중" : state?.turn ? "추가 지시" : "보내기";
  hint();
  if (!state) return;
  syncTools();
  renderModel();
  const progress = $("progress");
  const active = state.sessions.find(t => t.id === state.selected);
  const title = document.createElement("span"), line = document.createElement("b");
  title.textContent = active?.title || "";
  const mismatch = !!state.selected && !same;
  progress.classList.toggle("warn", mismatch || !ready || (!!state.selected && !state.online));
  line.textContent = !ready ? "재연결 중" : !state.selected ? "세션을 열거나 새로 만드세요" :
    state.readOnly ? "읽기 전용" : !state.online ? "연결 끊김 · 다시 열어 주세요" : mismatch ? "다른 세션 선택 · 전송 잠금" :
    state.request ? "응답 대기" : state.turn ? "작업 중" : "대기 중";
  const note = document.createElement("span");
  if (same && state.note && (state.online || state.readOnly) && ready && !state.request) note.textContent = state.note;
  const folded = $("sessionTools").hidden && !state.request;
  if (folded && stagedModel && same) title.textContent = "다음 · "+displayModel(stagedModel.model)+" · "+effortName(stagedModel.effort);
  progress.replaceChildren(line, folded && title.textContent ? title : note.textContent ? note : title);
}

function options(id, list, value) {
  const el = $(id);
  el.replaceChildren(...list.map(item => new Option(item.title,item.id)));
  if ([...el.options].some(x => x.value === value)) el.value = value;
}
function sessions(value) {
  options("session",state.sessions.filter(t => t.project === Number($("project").value)),value);
  if (!$("session").options.length) $("session").add(new Option("열린 세션 없음",""));
  buttons();
}
function change(op,project=Number($("project").value),id=$("session").value) {
  if ((photos.length || text.value) && !confirm("작성 중인 내용을 지우고 대화를 바꿀까요?")) return;
  catalog.close();
  send(op,{project,id});
}
function showCatalog() {
  const entries = $("entries");
  entries.replaceChildren();
  $("catalogTitle").textContent = state.request ? "요청이 온 대화" : "프로젝트와 세션";
  $("tools").hidden = !!state.request;
  state.projects.forEach((name,project) => {
    const sessionsHere = state.sessions.filter(t => t.project === project);
    if (state.request && !sessionsHere.some(t => t.id === state.selected)) return;
    const group = document.createElement("section"), heading = document.createElement("h3");
    heading.textContent = state.request ? name : name+" · "+sessionsHere.length+"개";
    group.append(heading);
    for (const session of sessionsHere) {
      if (state.request) {
        if (session.id === state.selected) {
          const detail = document.createElement("p");
          detail.textContent = session.title+" · "+session.id.slice(-8);
          const {info,routed} = modelFor(session);
          detail.append(document.createElement("br"),displayModel(routed || info.model)+" · 추론 "+effortName(info.effort));
          group.append(detail);
        }
        continue;
      }
      const button = document.createElement("button"), hint = document.createElement("small");
      const active = session.id === state.selected;
      button.textContent = session.title;
      if (active) button.setAttribute("aria-current","true");
      button.classList.toggle("history",!!session.history);
      hint.textContent = (session.history ? "이전 폴더 · 기록 보기" :
        active && state.online ? "현재 대화" : "열기")+" · "+session.id.slice(-8);
      const modelLine = document.createElement("span");
      modelLine.className = "model-line";
      const {info,routed,source} = modelFor(session);
      modelLine.textContent = source+" · "+displayModel(routed || info.model)+" · 추론 "+effortName(info.effort);
      button.append(modelLine,hint);
      button.onclick = () => {
        if (active && state.online) {
          $("project").value = String(project);
          sessions(session.id);
          catalog.close();
        } else change("open",project,session.id);
      };
      group.append(button);
    }
    if (!state.request) {
      const add = document.createElement("button");
      add.textContent = "＋ 새 세션";
      add.onclick = () => change("new",project,"");
      group.append(add);
    }
    entries.append(group);
  });
  if (!entries.childElementCount) entries.textContent = "PC에서 작업 대상을 확인하세요.";
  if (!catalog.open) catalog.showModal();
  buttons();
}
$("browse").onclick = () => {
  showCatalog();
  if (ready && !state.request && !pending && !loading) send("list");
};
$("closeCatalog").onclick = () => catalog.close();
$("refresh").onclick = $("reloadList").onclick = () => send("list");
$("project").onchange = () => sessions(state.selected);
$("session").onchange = buttons;
$("open").onclick = () => change("open");
$("new").onclick = () => change("new");

function bottom() { return feed.scrollHeight-feed.scrollTop-feed.clientHeight < 42; }
let follow = true;
function toEnd() {
  follow = true;
  feed.scrollTop = feed.scrollHeight;
  $("latest").hidden = true;
}
feed.onscroll = () => { follow = bottom(); $("latest").hidden = follow; };
$("latest").onclick = toEnd;
new ResizeObserver(() => { if (follow) toEnd(); }).observe(feed);
const sources = new WeakMap();
const previews = new Map();
function cancelPreviews() {
  for (const p of previews.values()) p.reject(Error("다시 연결한 뒤 열어 주세요."));
  previews.clear();
}
function loadMedia(key) {
  if (!state || !ready || socket?.readyState!==1) return Promise.reject(Error("연결을 확인하세요."));
  const request = crypto.randomUUID();
  return new Promise((resolve,reject) => {
    const timeout = setTimeout(() => {
      previews.delete(request);
      reject(Error("자료를 불러오지 못했습니다."));
    },30000);
    previews.set(request,{
      resolve: value => {clearTimeout(timeout);resolve(value);},
      reject: error => {clearTimeout(timeout);reject(error);}
    });
    socket.send(JSON.stringify({op:"preview",request,key,thread:state.selected,epoch:state.epoch}));
  });
}
const reader = window.createReader?.({load:loadMedia,notify:toast,resize:() => {if (follow) toEnd();}});
function messages(s,changed) {
  if (changed) {
    reader?.dispose(feed);
    cancelPreviews();
    feed.replaceChildren();
  }
  const rows = s.messages.length ? s.messages : [{who:"empty",text:s.readOnly ?
    "최근 기록에 표시할 메시지가 없습니다." : s.selected ?
    "첫 지시를 보내 대화를 시작하세요." : "전체 목록에서 프로젝트별 대화를 볼 수 있습니다."}];
  while (feed.children.length > rows.length) {
    reader?.dispose(feed.lastElementChild);
    feed.lastElementChild.remove();
  }
  rows.forEach((m,i) => {
    const el = feed.children[i] || document.createElement("article");
    const old = sources.get(el);
    if (old?.text!==m.text || old.who!==m.who || JSON.stringify(old.assets)!==JSON.stringify(m.assets)) {
      el.className = m.who;
      if (reader) reader.update(el,m);
      else el.textContent = m.text;
      sources.set(el,m);
    }
    if (!el.parentNode) feed.append(el);
  });
  if (follow || changed) toEnd();
}

function question(req) {
  reader?.close();
  catalog.close();
  text.blur();
  $("ask").classList.toggle("approval",req.approval);
  $("label").textContent = req.label + (req.options.length > 3 ? " · 선택지 "+req.options.length+"개" : "");
  $("detail").textContent = req.detail;
  $("detail").scrollTop = 0;
  $("choices").replaceChildren();
  $("choices").classList.toggle("stacked", !req.approval &&
    (req.options.length > 3 || req.options.some(label => label.length > 12)));
  req.options.forEach((label,index) => {
    const el = document.createElement("button");
    el.textContent = label;
    if (req.approval && label === "한 번 허용") el.className = "primary";
    el.onclick = () => {
      if (state?.request?.nonce !== req.nonce) return;
      const active = state.sessions.find(t => t.id === state.selected);
      if (req.approval && label === "한 번 허용" &&
          (!active || !confirm("PC에서 다음 명령을 한 번 실행할까요?\n"+
            state.projects[active.project]+"\n"+active.title+" · "+active.id.slice(-8)+"\n\n"+req.detail))) return;
      send("answer",{index,nonce:req.nonce});
    };
    $("choices").append(el);
  });
  $("choices").scrollTop = 0;
}
function render(s) {
  const prev = state;
  state = s;
  const changed = s.epoch !== prev?.epoch || s.selected !== prev?.selected;
  const newRequest = s.request && s.request.nonce !== prev?.request?.nonce;
  if (changed || newRequest || (s.turn && s.turn!==prev?.turn)) {
    stagedModel = null;
    modelDialog.close();
    clearPicker();
  }
  if (changed || newRequest) shortOpen = false;
  if (changed && prev) {
    clearDraft();
    $("toast").hidden = true;
  }
  if (newRequest || changed || JSON.stringify(prev.projects) !== JSON.stringify(s.projects) ||
      JSON.stringify(prev.sessions) !== JSON.stringify(s.sessions)) {
    const current = s.sessions.find(t => t.id === s.selected);
    options("project",s.projects.map((title,id) => ({title,id})),String(current?.project ?? ($("project").value || 0)));
    sessions(s.selected || $("session").value);
    if (catalog.open && !newRequest) showCatalog();
  } else if (catalog.open && !s.request && (prev.routedModel!==s.routedModel ||
             prev.settings?.model!==s.settings?.model || prev.settings?.effort!==s.settings?.effort)) {
    showCatalog();
  }
  $("ask").hidden = !s.request;
  $("desk").classList.toggle("waiting", !!s.request);
  $("composer").hidden = !s.selected || !!s.request || !!s.readOnly;
  if (newRequest) question(s.request);
  if (prev?.request && !s.request) {
    catalog.close();
    $("choices").replaceChildren();
    $("detail").textContent = $("label").textContent = "";
  }
  if (!prev) restore();
  if (newRequest || !!prev?.request !== !!s.request) placeNotice();
  if (changed || !!prev?.request !== !!s.request) viewport();
  messages(s,changed);
  buttons();
}

function reset(keepAccess = false) {
  modelDialog.close();
  stagedModel = null;
  clearPicker();
  for (const id of ["modelThread","modelLabel","modelDetails","modelSource","modelHelp","effortLabel"]) $(id).replaceChildren();
  $("modelInfo").hidden = true;
  reader?.close();
  reader?.dispose(feed);
  cancelPreviews();
  access = state = pending = null;
  ready = subscribed = false;
  clearTimeout(reconnect);
  if (!keepAccess) storage("localStorage","access",null);
  catalog.close();
  document.body.classList.remove("paired","compact");
  shortOpen = false;
  $("desk").hidden = $("alerts").hidden = $("toast").hidden = true;
  $("pair").hidden = false;
  $("join").disabled = false;
  for (const id of ["feed","label","detail","choices","project","session","progress","entries"]) $(id).replaceChildren();
  $("code").value = "";
  clearDraft();
  status("미연결");
}
async function alertEvent(m){
 if(m.event==="test"&&!m.pushed){toast("푸시 전송 실패 · 연결 중에는 화면 알림이 표시됩니다.");return}
 toast(m.body);
 if(!m.pushed&&subscribed&&"Notification" in window&&Notification.permission==="granted"){
  try{(await navigator.serviceWorker.ready).showNotification("Codex 모바일",{body:m.body,tag:m.event,icon:"/icon.png"})}catch{}
 }
}

function connect(code) {
  clearTimeout(reconnect);
  const w = new WebSocket(location.origin.replace(/^http/,"ws")+"/channel");
  socket = w;
  ready = false;
  $("join").disabled = true;
  status("연결 중");
  w.onopen = () => w.send(JSON.stringify({token:access,code}));
  w.onmessage = ev => {
    if (w !== socket) return;
    const m = JSON.parse(ev.data);
    if (m.kind === "preview") {
      const ref = previews.get(m.request);
      previews.delete(m.request);
      if (ref && m.epoch===state?.epoch && !m.error) ref.resolve(m);
      else ref?.reject(Error(m.error || "대화가 바뀌었습니다."));
      return;
    }
    if (m.kind === "denied") {
      socket = null;
      reset();
      toast("코드가 만료됐거나 이미 사용됐습니다. PC에서 확인하세요.");
      w.close();
      return;
    }
    if (m.kind === "welcome") {
      wait = 1000;
      access = m.token;
      vapid = m.vapid;
      subscribed = m.subscribed;
      $("alerts").textContent = subscribed ? "알림 끄기" : "알림 켜기";
      $("code").value = "";
      $("toast").hidden = $("pair").hidden = true;
      $("desk").hidden = $("alerts").hidden = false;
      document.body.classList.add("paired");
      status("연결됨",true);
      if (!storage("localStorage","access",access)) toast("저장소를 사용할 수 없어 새로고침하면 다시 연결해야 합니다.");
      return;
    }
    if (m.kind === "state") {
      const initial = !state;
      ready = true;
      render(m);
      if (initial && !m.selected) send("list");
      return;
    }
    if (m.kind === "alert") { alertEvent(m); return; }
    if (!pending || m.request !== pending.request) return;
    const op = pending.op;
    pending = null;
    if (m.kind === "error") {
      if (op==="models") modelDialog.close();
      catalog.close();
      toast(m.text);
    } else if (m.kind === "ack") {
      if (op==="models" && modelDialog.open && !state.turn && state.modelOptions?.length) setupPicker();
      if (op === "send") { stagedModel=null; clearDraft(); if (!state.request) toast("서버에 접수됐습니다."); }
      if (op === "push") {
        subscribed = !subscribed;
        $("alerts").textContent = subscribed ? "알림 끄기" : "알림 켜기";
      }
    }
    buttons();
  };
  w.onclose = e => {
    if (w !== socket) return;
    cancelPreviews();
    if (e.code === 4001 || e.code === 4002) {
      reset(e.code === 4001);
      toast(e.code === 4001 ? "다른 창에서 연결했습니다." : "PC에서 연결을 종료했습니다.");
      return;
    }
    if (pending) toast("전송 결과를 확인하지 못했습니다. PC에서 확인하세요.");
    ready = false;
    pending = null;
    status("연결 끊김");
    buttons();
    if (access) {
      reconnect = setTimeout(() => connect(),wait);
      wait = Math.min(15000,wait*2);
    } else {
      $("join").disabled = false;
      toast("PC 연결 창을 확인한 뒤 다시 시도하세요.");
    }
  };
}
$("join").onclick = () => {
  const value = $("code").value.replace(/\s/g,"");
  if (!/^\d{12}$/.test(value)) return toast("숫자 12자리를 입력하세요.");
  socket?.close();
  access = null;
  connect(value);
};
$("code").onkeydown = e => { if (e.key === "Enter" && !e.isComposing) $("join").click(); };
$("leave").onclick = $("unlink").onclick = () => {
  if (!confirm("이 기기의 연결과 알림을 해제할까요?")) return;
  if (socket?.readyState === 1) socket.send(JSON.stringify({op:"leave",request:crypto.randomUUID()}));
  socket?.close();
  socket = null;
  reset();
};
text.addEventListener("compositionstart", () => { composing = true; buttons(); });
text.addEventListener("compositionend", () => { composing = false; buttons(); });
text.oninput = event => {
  if (event.isComposing) composing = true;
  if (!text.value && !photos.length) uncertain = false;
  fitText();
  remember();
  buttons();
};
$("send").onclick = () => {
  if (loading || state?.readOnly) return;
  if (photos.length > (state?.photoLimit || 1))
    return toast("여러 장을 보내려면 PC에서 새 모바일 실행기로 다시 연결하세요.");
  const attachments = photos.length > 1 ? {images:photos} : {image:photos[0]||null};
  if (stagedModel && (state.turn || !state.modelOptions?.some(m=>m.model===stagedModel.model &&
      m.efforts.includes(stagedModel.effort)))) return toast("모델 선택을 다시 확인하세요.");
  send("send",{text:text.value,...attachments,...(stagedModel ? {selection:stagedModel} : {})});
};
$("attach").onclick = () => {
  if (photos.length >= photoLimit) return toast("사진은 최대 6장입니다. 먼저 한 장을 삭제하세요.");
  $("file").click();
};

async function compressPhoto(file) {
  const img = await createImageBitmap(file,{imageOrientation:"from-image"});
  const canvas = document.createElement("canvas");
  try {
    const scale = Math.min(1,1600/Math.max(img.width,img.height));
    const ctx = canvas.getContext("2d");
    // Keep six photos within the tab draft budget and the WebSocket frame.
    for (const ratio of [1,.8,.6]) {
      canvas.width = Math.max(1,Math.round(img.width*scale*ratio));
      canvas.height = Math.max(1,Math.round(img.height*scale*ratio));
      ctx.fillStyle = "white";
      ctx.fillRect(0,0,canvas.width,canvas.height);
      ctx.drawImage(img,0,0,canvas.width,canvas.height);
      for (const quality of [.86,.75,.65]) {
        const value = canvas.toDataURL("image/jpeg",quality);
        if (value.startsWith("data:image/jpeg;base64,") && value.length<=750000) return value;
      }
    }
    throw Error();
  } finally {
    img.close();
    canvas.width = canvas.height = 0;
  }
}

async function loadPhotos(files) {
  if (!files.length || pending || loading || !state?.selected || state.request || state.readOnly ||
      $("session").value !== state.selected) return;
  if (files.length + photos.length > photoLimit)
    return toast("사진은 최대 6장입니다. "+(photoLimit-photos.length)+"장까지 추가할 수 있어요.");
  const version = ++photoVersion, next = [...photos], skipped = [];
  loading = true;
  $("preview").hidden = false;
  buttons();
  try {
    for (const [i,file] of files.entries()) {
      $("size").textContent = "준비 중\n"+(i+1)+"/"+files.length;
      try {
        if (file.size>15*1024*1024 || !/^image\/(png|jpeg|webp|heic|heif)$/i.test(file.type)) throw Error();
        next.push(await compressPhoto(file));
      } catch { skipped.push(i+1); }
      if (version!==photoVersion) return;
    }
    showPhotos(next);
    $("photos").scrollLeft = $("photos").scrollWidth;
    remember();
    if (skipped.length)
      toast("선택한 사진 중 "+skipped.join(", ")+"번 제외 · 15MB 이하의 JPG, PNG, WebP를 사용하세요.");
  } finally {
    if (version===photoVersion) { loading=false; buttons(); }
  }
}
$("file").onchange = e => {
  const files = Array.from(e.target.files);
  e.target.value = "";
  loadPhotos(files);
};
text.onpaste = e => {
  if (e.clipboardData?.files.length) {
    e.preventDefault();
    loadPhotos(Array.from(e.clipboardData.files));
  }
};
if("serviceWorker" in navigator)navigator.serviceWorker.register("/sw.js").catch(()=>toast("화면 내 알림만 사용할 수 있습니다."));
$("alerts").onclick=async()=>{
 try{
  if(!("Notification" in window)||!("serviceWorker" in navigator)||!("PushManager" in window))return toast("HTTPS로 접속하고 iPhone은 홈 화면에 추가하세요.");
  if(!subscribed&&(await Notification.requestPermission())!=="granted")return toast("기기 설정에서 알림을 허용하세요.");
  const reg=await navigator.serviceWorker.ready;
  const old=await reg.pushManager.getSubscription();
  if(old)await old.unsubscribe();
  if(subscribed){send("push",{subscription:null});return}
  const key=Uint8Array.from(atob(vapid.replace(/-/g,"+").replace(/_/g,"/")+"=".repeat((4-vapid.length%4)%4)),c=>c.charCodeAt(0));
  const sub=await reg.pushManager.subscribe({userVisibleOnly:true,applicationServerKey:key});
  send("push",{subscription:sub.toJSON()});
 }catch{toast("푸시 설정 실패 · 연결 중 화면 알림은 계속됩니다.")}
};
if(access)connect();
