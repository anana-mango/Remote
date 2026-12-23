"use strict";
// Markdown is parsed into tokens; the controlling page never runs assistant markup.
window.createReader = ({load, resize, notify}) => {
  const lexer = new marked.Marked({gfm:true,breaks:true,extensions:[{
    name:"formula",level:"inline",
    start(source) {return source.search(/\\[([]|\$/);},
    tokenizer(source) {
      const match = /^(?:\\\[([\s\S]+?)\\\]|\\\((.+?)\\\)|\$\$([\s\S]+?)\$\$|\$([^\s$\n][^$\n]*?)\$(?!\d))/.exec(source);
      if (match) return {type:"formula",raw:match[0],text:match[1]||match[2]||match[3]||match[4],
                         display:!!(match[1]||match[3])};
    }
  }]});
  const $ = id => document.getElementById(id);
  const viewer = $("mediaView"), body = $("mediaBody"), controls = $("mediaTools");
  let current = null;
  function tag(name,cls="",text="") {
    const node = document.createElement(name);
    if (cls) node.className = cls;
    if (text) node.textContent = text;
    return node;
  }
  function action(label,handler) {
    const button = tag("button","",label);
    button.type = "button";
    button.onclick = handler;
    return button;
  }
  function close() {
    current = null;
    viewer.close();
    controls.replaceChildren();
    body.replaceChildren();
  }
  $("closeMedia").onclick = close;
  viewer.oncancel = close;
  function frame(info,live=false) {
    const iframe = tag("iframe","visual-frame");
    iframe.title = info.name;
    iframe.setAttribute("sandbox","allow-scripts");
    iframe.referrerPolicy = "no-referrer";
    iframe.onload = () => {
      iframe.onload = null;
      iframe.contentWindow.postMessage({format:info.format,value:info.value,run:live},"*");
    };
    iframe.src = "/viewer.html";
    return iframe;
  }
  function zoom(value) {
    body.firstElementChild.style.width = value+"%";
    if (body.firstElementChild.matches("iframe")) body.firstElementChild.style.height = value+"%";
  }
  function openMedia(info,source) {
    close();
    current = source;
    $("mediaTitle").textContent = info.name;
    const mode = info.format;
    if (mode==="table") {
      body.append(source.querySelector("table").cloneNode(true));
    } else if (mode==="image") {
      const img = tag("img","full-image");
      img.alt = info.name;
      img.src = info.value;
      body.append(img);
    } else if (mode==="markdown") {
      const article = tag("article","pc rich");
      body.append(article);
      markdown(article,info.value,[]);
    } else {
      body.append(frame(info));
    }
    if (mode==="html") {
      const width = tag("select");
      width.setAttribute("aria-label","시안 화면 너비");
      for (const [name,w] of [["화면 맞춤","100%"],["폰 390","390px"],["태블릿 820","820px"],["PC 1280","1280px"]])
        width.add(new Option(name,w));
      width.onchange = () => {body.firstElementChild.style.width = width.value;};
      controls.append(width);
      if (/<script\b|\son\w+\s*=/i.test(info.value)) {
        let running = false;
        const start = action("동작 실행",() => {
          if (!running && !confirm("이 시안의 스크립트를 격리된 화면에서 실행합니다. 신뢰하는 자료일 때만 진행하세요.")) return;
          running = !running;
          body.replaceChildren(frame(info,running));
          width.onchange();
          start.textContent = running ? "동작 중지" : "동작 실행";
        });
        controls.append(start);
      }
    } else if (mode!=="markdown") {
      for (const n of [100,150,200,300]) controls.append(action(n+"%",()=>zoom(n)));
    }
    viewer.showModal();
    body.scrollTo(0,0);
  }
  function codeBox(value,lang) {
    const box = tag("div","codebox"), pre = tag("pre"), code = tag("code");
    const tools = tag("div","code-tools");
    const copy = action("복사",async () => {
      try {await navigator.clipboard.writeText(value); notify("코드를 복사했습니다.");}
      catch {notify("코드를 길게 눌러 복사하세요.");}
    });
    tools.append(tag("span","",lang||"코드"),copy);
    code.textContent = value;
    pre.append(code);
    box.append(tools,pre);
    if (window.hljs && lang && value.length<24000 && hljs.getLanguage(lang)) {
      code.className = "language-"+lang;
      hljs.highlightElement(code);
    }
    return box;
  }
  function visual(info) {
    const box = tag("div","visual"), bar = tag("div","visual-tools");
    bar.append(tag("span","",info.name),action("크게 보기 ↗",()=>openMedia(info,box)));
    box.append(bar);
    if (info.format==="image") {
      const img = tag("img","photo");
      img.alt = info.name;
      img.onload = resize;
      img.onerror = () => img.replaceWith(tag("span","unavailable","이미지를 열 수 없습니다."));
      img.src = info.value;
      const enlarge = action("",()=>openMedia(info,box));
      enlarge.className = "photo-button";
      enlarge.append(img);
      box.append(enlarge);
    } else {
      const preview = frame(info);
      preview.loading = "lazy";
      box.append(preview);
      if (info.format==="html") bar.lastChild.textContent = "시안 열기 ↗";
    }
    return box;
  }
  function codeBlock(token) {
    const lang = (token.lang||"").trim().split(/\s/)[0].toLowerCase();
    const formats = new Map([["chart","chart"],["chartjs","chart"],["mermaid","mermaid"],["html","html"],["svg","svg"]]);
    const kind = formats.get(lang);
    if (lang==="math" || lang==="latex") return math(token.text,true);
    if (!kind || !/(\x60{3,}|~{3,})\s*$/.test(token.raw)) return codeBox(token.text,lang);
    const names = {chart:"그래프",mermaid:"다이어그램",html:"HTML 시안",svg:"벡터 이미지"};
    const block = visual({format:kind,value:token.text,name:names[kind]});
    const details = tag("details");
    details.append(tag("summary","","원문 코드"),codeBox(token.text,lang));
    block.append(details);
    return block;
  }
  function math(value,displayMode) {
    const span = tag("span",displayMode?"equation":"inline-math");
    try {
      katex.render(value,span,{displayMode,output:"mathml",trust:false,throwOnError:true,maxExpand:300,maxSize:12});
    } catch {span.textContent = value;}
    return span;
  }
  function table(token,assets) {
    const group = tag("div","table-block"), table = tag("table","reply-table");
    const size = token.header.length;
    const numbered = /^(번호|순번|순서|#|no\.?)$/i.test(token.header[0].text) ||
      (token.rows.length>0 && token.rows.every(row=>/^\d{1,3}$/.test(row[0].text)));
    if (numbered) table.classList.add("numbered");
    if (size===3) table.classList.add("three");
    const bar = tag("div","table-tools");
    const wrap = tag("div");
    if (size>3) {
      table.style.minWidth = (size-(numbered?1:0))*120+(numbered?44:0)+"px";
      wrap.className = "table-scroll";
      wrap.tabIndex = 0;
      wrap.setAttribute("role","region");
      wrap.setAttribute("aria-label","가로 스크롤 표");
    }
    const name = "표 · "+token.rows.length+"행";
    bar.append(tag("span","",name+(size>3?" · 좌우로 밀기":"")),
      action("표 크게 보기 ↗",()=>openMedia({format:"table",name},group)));
    function row(section,values,head) {
      const tr = section.insertRow();
      values.forEach((v,i)=>{
        const cell = tag(head?"th":"td",token.align[i]||"");
        if (head) cell.scope = "col";
        render(cell,v.tokens,assets);
        tr.append(cell);
      });
    }
    row(table.createTHead(),token.header,true);
    const tbody = table.createTBody();
    for (const values of token.rows) row(tbody,values,false);
    wrap.append(table);
    group.append(bar,wrap);
    return group;
  }
  function attachment(asset,label,inline) {
    const holder = tag("span","attachment");
    async function read(show) {
      try {
        holder.textContent = "자료를 여는 중…";
        const data = await load(asset.key);
        if (!holder.isConnected) return;
        const info = {...data,name:label || asset.name};
        holder.replaceChildren(inline ? visual(info) : button);
        if (show) openMedia(info,holder);
      } catch (e) {
        holder.replaceChildren(button,tag("span","unavailable",e.message));
      }
      resize();
    }
    const button = action((label||asset.name)+" ↗",()=>read(true));
    button.className = "open-file";
    holder.append(button);
    if (inline) {
      const observer = new IntersectionObserver(entries=>{
        if (entries.some(e=>e.isIntersecting)) {
          observer.disconnect();
          read(false);
        }
      },{rootMargin:"200px"});
      observer.observe(holder);
      observers.set(holder,observer);
    }
    return holder;
  }
  const observers = new WeakMap();
  function link(t,assets) {
    const name = t.text || "링크";
    const asset = assets.find(a=>a.href===t.href);
    if (asset) return attachment(asset,name,t.type==="image" || asset.visual);
    if (t.type==="image" && /^data:image\/(?:png|jpeg|webp|gif);base64,/i.test(t.href))
      return visual({name,format:"image",value:t.href});
    if (/^https?:\/\//i.test(t.href)) {
      const a = tag("a","",name+" ↗");
      a.href = t.href;
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      return a;
    }
    return tag("span","local-ref",name+" · PC에서 열기");
  }
  function render(parent,tokens,assets) {
    const tags = {paragraph:"p",strong:"strong",em:"em",del:"del",blockquote:"blockquote",list_item:"li"};
    for (const t of tokens || []) {
      let element;
      switch (t.type) {
        case "space": continue;
        case "br": case "hr": element = tag(t.type); break;
        case "table": element = table(t,assets); break;
        case "code": element = codeBlock(t); break;
        case "codespan": element = tag("code","",t.text); break;
        case "formula": element = math(t.text,t.display); break;
        case "checkbox": element = tag("span","check",t.checked?"☑ ":"☐ "); break;
        case "link": case "image": element = link(t,assets); break;
        case "html":
          if (/^<br\s*\/?>$/i.test(t.text.trim())) element = tag("br");
          else if (t.block && /^<(?:!doctype|html|svg|section|div|style)\b/i.test(t.text.trim()))
            element = visual({name:"미리보기",format:t.text.trim().startsWith("<svg")?"svg":"html",value:t.text});
          else parent.append(t.raw);
          break;
        case "list":
          element = tag(t.ordered?"ol":"ul");
          if (t.ordered) element.start = t.start;
          render(element,t.items,assets);
          break;
        case "heading":
          element = tag("h"+Math.min(6,t.depth+1));
          render(element,t.tokens,assets);
          break;
        case "text":
          if (t.tokens) render(parent,t.tokens,assets);
          else parent.append(t.text);
          break;
        default:
          if (Object.hasOwn(tags,t.type)) {
            element = tag(tags[t.type]);
            render(element,t.tokens,assets);
          } else parent.append(t.text||t.raw||"");
      }
      if (element) parent.append(element);
    }
  }
  const rendered = new WeakMap();
  function markdown(el,raw,assets) {
    for (const asset of assets) {
      if (asset.href?.includes(" ")) raw = raw.replaceAll("]("+asset.href+")","](<"+asset.href+">)");
    }
    // Preserve completed blocks when later tokens stream in. Replacing a
    // mounted iframe would reload the chart and discard any interaction.
    const old = rendered.get(el)||[], blocks = [];
    let unchanged = true;
    function block(key,build) {
      const prior = old[blocks.length];
      if (unchanged && prior?.key===key) {
        blocks.push(prior);
        return;
      }
      if (unchanged) {
        unchanged = false;
        for (const entry of old.slice(blocks.length)) for (const n of entry.nodes) {
          if (n.nodeType===1) dispose(n);
          n.remove();
        }
      }
      const part = document.createDocumentFragment();
      build(part);
      blocks.push({key,nodes:[...part.childNodes]});
      el.append(part);
    }
    for (const part of raw.split(/(\ue200visualize\ue202[^\ue201\n]+\ue201)/g)) {
      if (part.startsWith("\ue200visualize\ue202")) {
        let data;
        try {data = JSON.parse(part.split("\ue202")[1].slice(0,-1));} catch {}
        const asset = assets.find(a=>a.visual && a.href===data?.path);
        block(part+(asset?.key||""),node=>node.append(asset ? attachment(asset,data.title||"인터랙티브 시안",true)
                        : tag("span","unavailable","PC에서 시각화 확인")));
      } else if (part) {
        for (const t of lexer.lexer(part)) {
          if (t.type==="space") continue;
          const refs = assets.filter(a=>a.href && t.raw.includes(a.href)).map(a=>a.key);
          block(t.type+":"+t.raw+":"+refs.join(","),node=>render(node,[t],assets));
        }
      }
    }
    for (const a of assets) if (!a.href) block(a.key,node=>node.append(attachment(a,a.name,true)));
    if (unchanged) for (const entry of old.slice(blocks.length)) for (const n of entry.nodes) {
      if (n.nodeType===1) dispose(n);
      n.remove();
    }
    rendered.set(el,blocks);
  }
  function dispose(el) {
    if (current && el.contains(current)) close();
    observers.get(el)?.disconnect();
    for (const node of el.querySelectorAll(".attachment")) observers.get(node)?.disconnect();
  }
  function update(el,message) {
    const offsets = [...el.querySelectorAll(".table-scroll")].map(e=>e.scrollLeft);
    const assets = message.assets||[];
    try {
      if (message.who==="pc") {
        if (!rendered.has(el)) el.replaceChildren();
        el.classList.add("rich");
        markdown(el,message.text,assets);
      } else {
        dispose(el);
        rendered.delete(el);
        el.textContent = message.text;
        for (const asset of assets) if (!asset.href) el.append(attachment(asset,asset.name,true));
      }
    } catch {
      dispose(el);
      rendered.delete(el);
      el.textContent = message.text;
    }
    el.querySelectorAll(".table-scroll").forEach((v,i)=>{v.scrollLeft = offsets[i]||0;});
  }
  return {update,dispose,close,previewPhoto:(value,name,source)=>openMedia({value,name,format:"image"},source)};
};
