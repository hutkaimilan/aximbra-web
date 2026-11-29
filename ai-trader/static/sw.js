// Egyszerű service worker: telepíthető alkalmazás (PWA). Az adatokat nem gyorsítótárazza,
// mert egy kereskedőfelületen az elavult adat veszélyes.
self.addEventListener("install", (e) => self.skipWaiting());
self.addEventListener("activate", (e) => e.waitUntil(self.clients.claim()));
self.addEventListener("fetch", () => {});
