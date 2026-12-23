"use strict";
// This document always runs at an opaque origin. It has no access to pairing or RPC.
const stage = document.querySelector("main");
function library(name) {
  return new Promise((resolve,reject) => {
    const script = document.createElement("script");
    script.onload = resolve;
    script.onerror = reject;
    script.src = "/vendor/"+name+".js";
    document.head.append(script);
  });
}
async function diagram(source) {
  await library("mermaid");
  mermaid.initialize({startOnLoad:false,securityLevel:"strict",theme:"base",
    themeVariables:{primaryColor:"#e0f4ec",primaryBorderColor:"#278777",primaryTextColor:"#133b37",lineColor:"#526b70",fontFamily:"system-ui"},
    flowchart:{htmlLabels:false,useMaxWidth:true},maxTextSize:50000});
  const {svg} = await mermaid.render("mobileDiagram",source);
  stage.innerHTML = svg;
}
async function chart(source) {
  await library("chart");
  const cfg = JSON.parse(source);
  if (!cfg.data || !Array.isArray(cfg.data.datasets)) throw Error();
  cfg.options = {...cfg.options,animation:false,responsive:true,maintainAspectRatio:false};
  const canvas = document.createElement("canvas");
  stage.append(canvas);
  new Chart(canvas,cfg);
}
async function documentView(source, run) {
  const doc = new DOMParser().parseFromString(source,"text/html");
  const scripts = [...doc.querySelectorAll("script")];
  for (const node of doc.querySelectorAll("script,iframe,object,embed,link,meta,base,frame")) node.remove();
  for (const el of doc.querySelectorAll("a,area")) {
    if (!/^#[a-z0-9_-]+$/i.test(el.getAttribute("href")||"")) el.removeAttribute("href");
  }
  const styles = [...doc.head.querySelectorAll("style")].map(node=>node.textContent).join("\n");
  const css = document.createElement("style");
  css.textContent = styles;
  document.head.append(css);
  if (!run) {
    stage.replaceChildren(DOMPurify.sanitize(doc.body.innerHTML,{
      RETURN_DOM_FRAGMENT:true,FORBID_TAGS:["iframe","object","embed","meta","base","script","link"]
    }));
    return;
  }
  // Explicit interaction only. No external script URLs are fetched.
  stage.replaceChildren(...doc.body.childNodes);
  for (const node of scripts) {
    const src = node.getAttribute("src");
    if (src) {
      if (/\bchart\.js\b/i.test(src)) await library("chart");
      else if (/\bmermaid\b/i.test(src)) await library("mermaid");
      else stage.insertAdjacentText("beforeend","외부 스크립트를 불러올 수 없습니다.");
    } else {
      const script = document.createElement("script");
      script.type = node.type || "text/javascript";
      script.textContent = node.textContent;
      document.body.append(script);
    }
  }
  document.dispatchEvent(new Event("DOMContentLoaded"));
  window.dispatchEvent(new Event("load"));
}
window.addEventListener("message",async event => {
  if (event.source!==parent || event.origin!==location.origin) return;
  const {format,value,run} = event.data;
  stage.replaceChildren();
  try {
    if (format==="html") return await documentView(value,run);
    stage.className = "plot";
    if (format==="mermaid") await diagram(value);
    else if (format==="chart") await chart(value);
    else if (format==="svg") stage.innerHTML = DOMPurify.sanitize(value,{USE_PROFILES:{svg:true,svgFilters:true}});
  } catch {
    stage.textContent = "이 자료를 표시할 수 없습니다. 원문을 확인하세요.";
  }
},{once:true});
