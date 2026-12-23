self.addEventListener("install",()=>self.skipWaiting());
self.addEventListener("activate",e=>e.waitUntil(self.clients.claim()));
self.addEventListener("push",e=>{
 const m=e.data?.json()||{};
 e.waitUntil(self.registration.showNotification("Codex 모바일",{body:m.body||"새 소식이 있습니다.",icon:"/icon.png",tag:m.event||"codex"}));
});
self.addEventListener("notificationclick",e=>{
 e.notification.close();
 e.waitUntil(self.clients.matchAll({type:"window",includeUncontrolled:true}).then(p=>p.length?p[0].focus():self.clients.openWindow("/")));
});
