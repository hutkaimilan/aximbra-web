// Service worker: telepíthető alkalmazás (PWA). Semmit nem gyorsítótáraz, mert egy kereskedőfelületen az elavult
// adat veszélyes. Új verzió aktiválásakor a nyitott ablakokat újratölti, hogy mindig a legfrissebb felület fusson.
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (e) => e.waitUntil((async () => {
  await self.clients.claim();
  const wins = await self.clients.matchAll({type: "window"});
  for (const w of wins) { try { w.navigate(w.url); } catch (err) { /* régi böngésző: a következő megnyitás frissít */ } }
})()));
self.addEventListener("fetch", () => {});
