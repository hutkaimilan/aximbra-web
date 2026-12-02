import { useEffect, useRef, useState } from "react";
import { useLang } from "../i18n";
import "./axi3d.css";

/* Axi, élő 3D figura a hero-ban.
 * - Egérrel / ujjal körbeforgatható (a Three.js csak akkor töltődik be, amikor
 *   Axi a képernyőre ér, hogy a lap első betöltése ne lassuljon).
 * - Kérdezni lehet tőle: a válasz a backend /api/axi/ask végpontjáról jön.
 * - A modell a referenciaképből készült (TRELLIS); a telefon zöld kijelzőjét
 *   betöltéskor márkaszínű, világító kijelzőre cseréljük. */

const T = {
  hu: {
    hint: "Forgasd meg · kérdezz tőle",
    ph: "Kérdezz Axitól…",
    send: "Küldés",
    hello: "Szia, Axi vagyok! Kérdezz bármit az AXIMBRA agentekről.",
    thinking: "Gondolkodom…",
    error: "Most nem érem el az agyamat. Írj nekünk a Kapcsolat űrlapon!",
    chips: ["Mit csinál egy AI agent?", "Mennyi idő beállítani?", "Mi az ingyenes első ügyfél?"],
    alt: "Axi, az AXIMBRA 3D figurája",
  },
  en: {
    hint: "Spin me · ask me anything",
    ph: "Ask Axi…",
    send: "Send",
    hello: "Hi, I'm Axi! Ask me anything about AXIMBRA's agents.",
    thinking: "Thinking…",
    error: "I can't reach my brain right now. Drop us a line on the contact form!",
    chips: ["What does an AI agent do?", "How long does setup take?", "What's the free first client?"],
    alt: "Axi, AXIMBRA's 3D character",
  },
  de: {
    hint: "Dreh mich · frag mich",
    ph: "Frag Axi…",
    send: "Senden",
    hello: "Hallo, ich bin Axi! Frag mich alles über die Agenten von AXIMBRA.",
    thinking: "Ich denke nach…",
    error: "Ich erreiche mein Gehirn gerade nicht. Schreib uns übers Kontaktformular!",
    chips: ["Was macht ein KI-Agent?", "Wie lange dauert die Einrichtung?", "Was ist der kostenlose erste Kunde?"],
    alt: "Axi, die 3D-Figur von AXIMBRA",
  },
};

/** A textúrán a telefon élénkzöld kijelzőjét sötétlila, világító kijelzőre cseréli. */
function recolorPhone(THREE, tex) {
  const img = tex.image;
  if (!img || !img.width) return null;
  const c = document.createElement("canvas");
  c.width = img.width; c.height = img.height;
  const g = c.getContext("2d", { willReadFrequently: true });
  g.drawImage(img, 0, 0);
  const id = g.getImageData(0, 0, c.width, c.height);
  const d = id.data;
  const em = g.createImageData(c.width, c.height);
  const e = em.data;
  let hits = 0;
  for (let i = 0; i < d.length; i += 4) {
    const r = d[i], gr = d[i + 1], b = d[i + 2];
    if (gr > 110 && gr - Math.max(r, b) > 60) {
      const k = Math.min(1, (gr - Math.max(r, b)) / 140);
      d[i] = 40 + 60 * k; d[i + 1] = 20 + 40 * k; d[i + 2] = 120 + 110 * k;
      e[i] = 40; e[i + 1] = 160 * k; e[i + 2] = 255 * k; e[i + 3] = 255;
      hits++;
    } else { e[i + 3] = 255; }
  }
  if (!hits) return null;
  g.putImageData(id, 0, 0);
  const ec = document.createElement("canvas");
  ec.width = c.width; ec.height = c.height;
  ec.getContext("2d").putImageData(em, 0, 0);
  const map = new THREE.CanvasTexture(c);
  const emissiveMap = new THREE.CanvasTexture(ec);
  for (const t of [map, emissiveMap]) {
    t.flipY = tex.flipY; t.colorSpace = THREE.SRGBColorSpace;
    t.wrapS = tex.wrapS; t.wrapT = tex.wrapT; t.channel = tex.channel;
  }
  return { map, emissiveMap };
}

export const Axi3D = () => {
  const { lang } = useLang();
  const tx = T[lang] || T.en;
  const mountRef = useRef(null);
  const talkRef = useRef(0); // 0..1: beszél-e éppen (a figura bólint, fénylik)
  const [state, setState] = useState("idle"); // idle | loading | ready | failed
  const [q, setQ] = useState("");
  const [busy, setBusy] = useState(false);
  const [answer, setAnswer] = useState(tx.hello);
  const [shown, setShown] = useState("");
  const historyRef = useRef([]);

  useEffect(() => { setAnswer(tx.hello); }, [tx.hello]);

  // Gépelés-hatás a válaszra.
  useEffect(() => {
    setShown("");
    let i = 0;
    talkRef.current = 1;
    const id = setInterval(() => {
      i += 2;
      setShown(answer.slice(0, i));
      if (i >= answer.length) { clearInterval(id); talkRef.current = 0; }
    }, 18);
    return () => clearInterval(id);
  }, [answer]);

  useEffect(() => {
    const mount = mountRef.current;
    if (!mount) return;
    let disposed = false;
    let cleanup = () => {};

    const start = async () => {
      setState("loading");
      let THREE, GLTFLoader, OrbitControls;
      try {
        THREE = await import("three");
        ({ GLTFLoader } = await import("three/examples/jsm/loaders/GLTFLoader.js"));
        ({ OrbitControls } = await import("three/examples/jsm/controls/OrbitControls.js"));
      } catch { setState("failed"); return; }
      if (disposed) return;

      let renderer;
      try {
        renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true, powerPreference: "high-performance" });
      } catch { setState("failed"); return; }
      renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
      renderer.outputColorSpace = THREE.SRGBColorSpace;
      renderer.toneMapping = THREE.ACESFilmicToneMapping;
      renderer.toneMappingExposure = 1.15;
      renderer.domElement.className = "axi3d-canvas";
      mount.appendChild(renderer.domElement);

      const scene = new THREE.Scene();
      const camera = new THREE.PerspectiveCamera(30, 1, 0.05, 50);
      camera.position.set(0, 0.05, 3.1);

      scene.add(new THREE.HemisphereLight(0xdfe6ff, 0x1a1030, 1.1));
      const key = new THREE.DirectionalLight(0xffffff, 2.2); key.position.set(1.5, 2, 2.5); scene.add(key);
      const rimM = new THREE.PointLight(0xc81fff, 18, 8); rimM.position.set(-2, 0.8, -1.5); scene.add(rimM);
      const rimC = new THREE.PointLight(0x00e9ff, 16, 8); rimC.position.set(2, -0.2, -1.2); scene.add(rimC);

      // Talapzat: világító gyűrű a figura alatt.
      const ring = new THREE.Mesh(
        new THREE.TorusGeometry(0.62, 0.012, 16, 120),
        new THREE.MeshBasicMaterial({ color: 0x00e9ff, transparent: true, opacity: 0.85 })
      );
      ring.rotation.x = Math.PI / 2;
      ring.position.y = -0.62;
      scene.add(ring);
      const ring2 = new THREE.Mesh(
        new THREE.TorusGeometry(0.78, 0.006, 16, 120),
        new THREE.MeshBasicMaterial({ color: 0xc81fff, transparent: true, opacity: 0.55 })
      );
      ring2.rotation.x = Math.PI / 2;
      ring2.position.y = -0.64;
      scene.add(ring2);

      const controls = new OrbitControls(camera, renderer.domElement);
      controls.enableDamping = true;
      controls.dampingFactor = 0.08;
      controls.enablePan = false;
      controls.enableZoom = false;
      controls.rotateSpeed = 0.9;
      controls.minPolarAngle = Math.PI * 0.32;
      controls.maxPolarAngle = Math.PI * 0.62;
      controls.autoRotate = true;
      controls.autoRotateSpeed = 1.1;
      controls.target.set(0, 0, 0);
      let idleTimer = 0;
      const onStart = () => { controls.autoRotate = false; clearTimeout(idleTimer); };
      const onEnd = () => { idleTimer = setTimeout(() => { controls.autoRotate = true; }, 3500); };
      controls.addEventListener("start", onStart);
      controls.addEventListener("end", onEnd);

      const pivot = new THREE.Group();
      scene.add(pivot);

      try {
        const gltf = await new GLTFLoader().loadAsync("/media/axi.glb");
        if (disposed) return;
        const model = gltf.scene;
        // A textúrában már benne van a referenciakép fénye; ha mi is
        // megvilágítjuk, sötét és sáros lesz. Ezért fény nélküli anyagot kap,
        // így pontosan a referenciakép színei látszanak.
        model.traverse((o) => {
          if (o.isMesh && o.material && o.material.map) {
            const re = recolorPhone(THREE, o.material.map);
            const map = re ? re.map : o.material.map;
            map.anisotropy = renderer.capabilities.getMaxAnisotropy();
            const old = o.material;
            o.material = new THREE.MeshBasicMaterial({ map, toneMapped: false });
            old.dispose();
          }
        });
        // Középre és egységnyi magasságra.
        const box = new THREE.Box3().setFromObject(model);
        const size = box.getSize(new THREE.Vector3());
        const center = box.getCenter(new THREE.Vector3());
        const s = 1.25 / Math.max(size.y, size.x, size.z);
        model.scale.setScalar(s);
        model.position.set(-center.x * s, -center.y * s, -center.z * s);
        pivot.add(model);
      } catch {
        setState("failed");
        return;
      }
      setState("ready");

      const resize = () => {
        const w = mount.clientWidth, h = mount.clientHeight;
        renderer.setSize(w, h, false);
        camera.aspect = w / Math.max(h, 1);
        camera.updateProjectionMatrix();
      };
      resize();
      const ro = new ResizeObserver(resize);
      ro.observe(mount);

      let raf = 0, visible = true, talk = 0;
      const clock = new THREE.Clock();
      const frame = () => {
        const t = clock.getElapsedTime();
        talk += (talkRef.current - talk) * 0.12;
        pivot.position.y = Math.sin(t * 1.4) * 0.025;
        // Beszéd közben enyhe bólogatás és előredőlés.
        pivot.rotation.x = talk * (0.05 * Math.sin(t * 9) + 0.04);
        ring.scale.setScalar(1 + 0.04 * Math.sin(t * 2.2) + talk * 0.08 * (0.5 + 0.5 * Math.sin(t * 14)));
        ring.material.opacity = 0.6 + 0.3 * Math.sin(t * 2.2) + talk * 0.2;
        ring2.rotation.z = t * 0.4;
        rimC.intensity = 16 + talk * 14 * (0.5 + 0.5 * Math.sin(t * 12));
        controls.update();
        renderer.render(scene, camera);
        raf = requestAnimationFrame(frame);
      };
      const play = () => { if (!raf && visible && !document.hidden) { clock.getDelta(); raf = requestAnimationFrame(frame); } };
      const pause = () => { cancelAnimationFrame(raf); raf = 0; };
      const io = new IntersectionObserver(([en]) => { visible = en.isIntersecting; visible ? play() : pause(); });
      io.observe(mount);
      const onVis = () => (document.hidden ? pause() : play());
      document.addEventListener("visibilitychange", onVis);
      play();

      cleanup = () => {
        pause();
        clearTimeout(idleTimer);
        io.disconnect(); ro.disconnect();
        document.removeEventListener("visibilitychange", onVis);
        controls.dispose();
        scene.traverse((o) => {
          if (o.geometry) o.geometry.dispose();
          if (o.material) {
            for (const k of ["map", "emissiveMap", "normalMap", "roughnessMap", "metalnessMap"]) o.material[k]?.dispose?.();
            o.material.dispose();
          }
        });
        renderer.dispose();
        renderer.domElement.remove();
      };
    };

    // Csak akkor töltünk be, ha Axi a képernyő közelébe ér.
    const lazy = new IntersectionObserver(([en]) => {
      if (en.isIntersecting) { lazy.disconnect(); start(); }
    }, { rootMargin: "300px" });
    lazy.observe(mount);

    return () => { disposed = true; lazy.disconnect(); cleanup(); };
  }, []);

  const ask = async (question) => {
    const text = (question || "").trim();
    if (!text || busy) return;
    setBusy(true);
    setQ("");
    setAnswer(tx.thinking);
    try {
      const res = await fetch(`${process.env.REACT_APP_BACKEND_URL}/api/axi/ask`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ question: text, lang, history: historyRef.current.slice(-2) }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || !data.answer) throw new Error("bad");
      historyRef.current = [...historyRef.current, { q: text, a: data.answer }].slice(-4);
      setAnswer(data.answer);
    } catch {
      setAnswer(tx.error);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className={`axi3d axi3d-${state}`} data-testid="axi3d">
      <div className="axi3d-glow" aria-hidden="true" />
      <div className="axi3d-bubble" aria-live="polite">
        <span className="axi3d-name">AXI</span>
        <p>{shown}<span className={`axi3d-caret${busy ? " on" : ""}`} /></p>
      </div>
      <div className="axi3d-stage" ref={mountRef} role="img" aria-label={tx.alt}>
        {state !== "ready" && <div className="axi3d-loader" aria-hidden="true"><i /><i /><i /></div>}
        <div className="axi3d-hint" aria-hidden="true">⟲ {tx.hint}</div>
      </div>
      <div className="axi3d-chips">
        {tx.chips.map((c) => (
          <button type="button" key={c} onClick={() => ask(c)} disabled={busy}>{c}</button>
        ))}
      </div>
      <form className="axi3d-form" onSubmit={(e) => { e.preventDefault(); ask(q); }}>
        <input value={q} onChange={(e) => setQ(e.target.value)} placeholder={tx.ph} maxLength={400}
          aria-label={tx.ph} data-testid="axi3d-input" />
        <button type="submit" disabled={busy || !q.trim()} data-testid="axi3d-send">{tx.send}</button>
      </form>
    </div>
  );
};
