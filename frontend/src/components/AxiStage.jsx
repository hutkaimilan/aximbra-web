import { useEffect, useRef, useState } from "react";
import { useLang } from "../i18n";
import "./axi.css";

/* Axi a hero-ban.
 *
 * A klipben Axi egy zöld kijelzős telefont tart. A videót WebGL-ben kulcsozzuk:
 * a zöld pixelek átlátszóvá válnak, és mögöttük élő, kódból rajzolt telefon-
 * kijelző látszik. A telefon mozog a kézben, ezért minden képkockán
 * megkeressük a zöld terület keretét egy kis vásznon, és a kijelzőt (meg a
 * telefonból kirepülő kártyákat) arra a helyre tesszük. Ez csak transform, tehát
 * a gépi szálat nem terheli, a megjelenítés a monitor frissítési frekvenciáján
 * megy.
 *
 * Ha nincs WebGL, vagy a látogató csökkentett mozgást kért: állókép, kijelzővel. */

const TEXT = {
  hu: {
    call: "Hívás folyamatban",
    typing: ["Szia! Itt az Aximbra agent.", "Foglalás rögzítve, 14:30.", "Visszahívást kérsz? Kész."],
    chips: [["📞", "Hívás fogadva", "2 mp alatt"], ["📅", "Időpont rögzítve", "csütörtök 14:30"], ["✉️", "Levél rendezve", "17 → 3 fontos"]],
    alt: "Axi, az AXIMBRA arca, telefonnal a kezében, amin az agent dolgozik",
  },
  en: {
    call: "Call in progress",
    typing: ["Hi! This is the Aximbra agent.", "Booking saved, 2:30 pm.", "Want a callback? Done."],
    chips: [["📞", "Call answered", "in 2 seconds"], ["📅", "Booking saved", "Thursday 2:30 pm"], ["✉️", "Inbox sorted", "17 → 3 that matter"]],
    alt: "Axi, the face of AXIMBRA, holding a phone where the agent is working",
  },
  de: {
    call: "Anruf läuft",
    typing: ["Hallo! Hier ist der Aximbra-Agent.", "Termin gebucht, 14:30.", "Rückruf gewünscht? Erledigt."],
    chips: [["📞", "Anruf angenommen", "in 2 Sekunden"], ["📅", "Termin gebucht", "Donnerstag 14:30"], ["✉️", "Postfach sortiert", "17 → 3 wichtig"]],
    alt: "Axi, das Gesicht von AXIMBRA, mit einem Telefon in der Hand, auf dem der Agent arbeitet",
  },
};

const VERT = `attribute vec2 p; varying vec2 uv;
void main(){ uv = vec2(p.x * 0.5 + 0.5, 0.5 - p.y * 0.5); gl_Position = vec4(p, 0.0, 1.0); }`;

/* Zöld-dominancia alapú kulcs: a bőr, a fa és a kékeszöld lámpafény nem kerül
 * átlátszóra, a telefon élénk zöldje igen. A szélén a zöld szórt fényét
 * visszavágjuk, hogy ne maradjon zöld keret. */
const FRAG = `precision mediump float; varying vec2 uv; uniform sampler2D tex;
void main(){
  vec4 c = texture2D(tex, uv);
  float k = c.g - max(c.r, c.b);
  float a = 1.0 - smoothstep(0.10, 0.28, k);
  float spill = max(c.r, c.b);
  c.g = min(c.g, spill + 0.04);
  gl_FragColor = vec4(c.rgb * a, a);
}`;

function compile(gl, type, src) {
  const s = gl.createShader(type);
  gl.shaderSource(s, src);
  gl.compileShader(s);
  return gl.getShaderParameter(s, gl.COMPILE_STATUS) ? s : null;
}

export const AxiStage = () => {
  const { lang } = useLang();
  const tx = TEXT[lang] || TEXT.en;
  const stageRef = useRef(null);
  const videoRef = useRef(null);
  const canvasRef = useRef(null);
  const screenRef = useRef(null);
  const flyRef = useRef(null);
  const [mode, setMode] = useState("pending"); // pending | live | still
  const [line, setLine] = useState(0);
  const [sound, setSound] = useState(false);

  // Hang csak kattintásra: a böngésző hangos automatikus lejátszást nem enged.
  // Hangnál az eredeti (előre játszott) klip megy, hangtalanul a boomerang-hurok.
  const toggleSound = () => {
    const v = videoRef.current;
    if (!v) return;
    const next = !sound;
    v.muted = !next;
    v.src = next ? "/media/axi-voice.mp4" : "/media/axi-loop.mp4";
    v.currentTime = 0;
    v.play().catch(() => {});
    setSound(next);
  };

  // A telefon kijelzőjén körbeforgó üzenetek (CSS-ből nem megy: szöveg cseréje).
  useEffect(() => {
    const id = setInterval(() => setLine((n) => (n + 1) % 3), 2600);
    return () => clearInterval(id);
  }, []);

  useEffect(() => {
    const stage = stageRef.current, video = videoRef.current, canvas = canvasRef.current;
    if (!stage || !video || !canvas) return;
    const reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const gl = canvas.getContext("webgl", { alpha: true, premultipliedAlpha: true, antialiased: false, powerPreference: "high-performance" });
    const vs = gl && compile(gl, gl.VERTEX_SHADER, VERT);
    const fs = gl && compile(gl, gl.FRAGMENT_SHADER, FRAG);
    const prog = vs && fs && gl.createProgram();
    if (prog) { gl.attachShader(prog, vs); gl.attachShader(prog, fs); gl.linkProgram(prog); }
    // Állókép: a telefon helye az első képkockáról ismert (a kép 0..1 tartományában).
    const stillPlace = () => {
      const r = stage.getBoundingClientRect();
      const b = [0.743, 0.383, 0.924, 0.722], pad = 0.008;
      const x = (b[0] - pad) * r.width, y = (b[1] - pad) * r.height;
      const bw = (b[2] - b[0] + pad * 2) * r.width, bh = (b[3] - b[1] + pad * 2) * r.height;
      if (screenRef.current) screenRef.current.style.transform = `translate3d(${x}px,${y}px,0) scale(${bw / 120},${bh / 260})`;
    };
    if (!prog || !gl.getProgramParameter(prog, gl.LINK_STATUS) || reduce) {
      setMode("still");
      stillPlace();
      const sro = new ResizeObserver(stillPlace);
      sro.observe(stage);
      return () => sro.disconnect();
    }

    gl.useProgram(prog);
    const buf = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, buf);
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]), gl.STATIC_DRAW);
    const loc = gl.getAttribLocation(prog, "p");
    gl.enableVertexAttribArray(loc);
    gl.vertexAttribPointer(loc, 2, gl.FLOAT, false, 0, 0);
    const texture = gl.createTexture();
    gl.bindTexture(gl.TEXTURE_2D, texture);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
    gl.clearColor(0, 0, 0, 0);

    // Kis vászon a zöld terület keretének megkereséséhez.
    const probe = document.createElement("canvas");
    // Nagyobb felbontás: a keret élei így ~3 px-nál nem ugranak (a 54 x 68
    // vásznon egy pont ~6 px volt, az remegett).
    probe.width = 144; probe.height = 180;
    const pg = probe.getContext("2d", { willReadFrequently: true });
    // Az elmosott, simított keret: [x0, y0, x1, y1] a kép 0..1 tartományában.
    let box = null;
    let size = { w: 1, h: 1 };
    let alive = true;
    let onscreen = true;
    let handle = 0;
    let usingVfc = false;

    const resize = () => {
      const r = stage.getBoundingClientRect();
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      size = { w: r.width, h: r.height };
      canvas.width = Math.round(r.width * dpr);
      canvas.height = Math.round(r.height * dpr);
      gl.viewport(0, 0, canvas.width, canvas.height);
    };
    resize();
    const ro = new ResizeObserver(resize);
    ro.observe(stage);

    const findPhone = () => {
      pg.drawImage(video, 0, 0, probe.width, probe.height);
      const d = pg.getImageData(0, 0, probe.width, probe.height).data;
      let x0 = 1e9, y0 = 1e9, x1 = -1, y1 = -1, n = 0;
      for (let y = 0; y < probe.height; y++) {
        for (let x = 0; x < probe.width; x++) {
          const i = (y * probe.width + x) * 4;
          const r = d[i], g = d[i + 1], b = d[i + 2];
          if (g > 120 && g - Math.max(r, b) > 80) {
            n++;
            if (x < x0) x0 = x; if (x > x1) x1 = x;
            if (y < y0) y0 = y; if (y > y1) y1 = y;
          }
        }
      }
      if (n < 120) return;
      const t = [x0 / probe.width, y0 / probe.height, (x1 + 1) / probe.width, (y1 + 1) / probe.height];
      // Erős simítás + holtsáv: a zaj ne mozgassa a kijelzőt, a valódi mozgást kövesse.
      box = box ? box.map((v, i) => (Math.abs(t[i] - v) < 0.0025 ? v : v + (t[i] - v) * 0.18)) : t;
    };

    const place = () => {
      if (!box) return;
      const { w, h } = size;
      // Kicsit túlnyúlik a kereten: a kulcsolt szél alatt se maradjon rés.
      const pad = 0.012;
      const x = (box[0] - pad) * w, y = (box[1] - pad) * h;
      const bw = (box[2] - box[0] + pad * 2) * w, bh = (box[3] - box[1] + pad * 2) * h;
      const s = screenRef.current, f = flyRef.current;
      if (s) s.style.transform = `translate3d(${x.toFixed(2)}px,${y.toFixed(2)}px,0) scale(${(bw / 120).toFixed(4)},${(bh / 260).toFixed(4)})`;
      if (f) f.style.transform = `translate3d(${(x + bw / 2).toFixed(2)}px,${(y + bh * 0.28).toFixed(2)}px,0)`;
    };

    const draw = () => {
      if (!alive || video.readyState < 2) return;
      findPhone();
      place();
      gl.bindTexture(gl.TEXTURE_2D, texture);
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, video);
      gl.clear(gl.COLOR_BUFFER_BIT);
      gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
      setMode((m) => (m === "live" ? m : "live"));
    };

    // A képkocka megjelenésekor rajzolunk (nem előbb, nem utóbb): a videó 24
    // kocka/mp, a rajzolás pontosan ehhez igazodik, felesleges munka nélkül.
    const loop = () => {
      draw();
      if (!alive) return;
      if (usingVfc) handle = video.requestVideoFrameCallback(loop);
      else handle = requestAnimationFrame(loop);
    };
    const kick = () => {
      if (!alive || !onscreen) return;
      usingVfc = typeof video.requestVideoFrameCallback === "function";
      if (usingVfc) handle = video.requestVideoFrameCallback(loop);
      else handle = requestAnimationFrame(loop);
    };
    const stop = () => {
      if (usingVfc && video.cancelVideoFrameCallback) video.cancelVideoFrameCallback(handle);
      else cancelAnimationFrame(handle);
    };

    const io = new IntersectionObserver(([e]) => {
      onscreen = e.isIntersecting;
      if (onscreen && !document.hidden) { video.play().catch(() => {}); stop(); kick(); }
      else { video.pause(); stop(); }
    }, { threshold: 0.05 });
    io.observe(stage);

    const onVis = () => {
      if (document.hidden) { video.pause(); stop(); }
      else if (onscreen) { video.play().catch(() => {}); stop(); kick(); }
    };
    document.addEventListener("visibilitychange", onVis);
    // Ha a lejátszást a böngésző most elutasítja (háttérlap, energiatakarékosság),
    // nem ragadunk az állóképnél: a lap láthatóvá válásakor (onVis) újra próbáljuk.
    video.play().then(kick).catch((e) => {
      if (e && e.name === "NotSupportedError") { setMode("still"); stillPlace(); }
    });

    // Dőlés az egér után: csak transform, a megjelenítő szál viszi.
    let tx_ = 0, ty_ = 0, cx = 0, cy = 0, tilting = 0;
    const tilt = () => {
      cx += (tx_ - cx) * 0.12; cy += (ty_ - cy) * 0.12;
      stage.style.transform = `perspective(1100px) rotateY(${cx.toFixed(3)}deg) rotateX(${cy.toFixed(3)}deg)`;
      if (Math.abs(tx_ - cx) > 0.01 || Math.abs(ty_ - cy) > 0.01) tilting = requestAnimationFrame(tilt);
      else tilting = 0;
    };
    const onMove = (e) => {
      const r = stage.getBoundingClientRect();
      const nx = ((e.clientX - r.left) / r.width - 0.5), ny = ((e.clientY - r.top) / r.height - 0.5);
      tx_ = Math.max(-1, Math.min(1, nx)) * 7; ty_ = -Math.max(-1, Math.min(1, ny)) * 5;
      if (!tilting) tilting = requestAnimationFrame(tilt);
    };
    const onLeave = () => { tx_ = 0; ty_ = 0; if (!tilting) tilting = requestAnimationFrame(tilt); };
    window.addEventListener("pointermove", onMove, { passive: true });
    document.addEventListener("pointerleave", onLeave);

    return () => {
      alive = false;
      stop();
      cancelAnimationFrame(tilting);
      io.disconnect(); ro.disconnect();
      document.removeEventListener("visibilitychange", onVis);
      window.removeEventListener("pointermove", onMove);
      document.removeEventListener("pointerleave", onLeave);
      const ext = gl.getExtension("WEBGL_lose_context");
      if (ext) ext.loseContext();
    };
  }, []);

  return (
    <div className={`axi axi-${mode}`} data-testid="axi-stage">
      <div className="axi-glow" aria-hidden="true" />
      <div className="axi-3d" ref={stageRef} role="img" aria-label={tx.alt}>
        <div className="axi-card">
          <div className="axi-ring" aria-hidden="true" />
          <div className="axi-inner">
            {/* Élő telefon-kijelző: a kulcsolt (átlátszó) zöld terület mögött. */}
            <div className="axi-screen" ref={screenRef} aria-hidden="true">
              <div className="axi-scr-top">AXIMBRA</div>
              <div className="axi-scr-orb"><i /><i /><i /><b /></div>
              <div className="axi-scr-call">{tx.call}</div>
              <div className="axi-scr-wave">{Array.from({ length: 11 }, (_, i) => <i key={i} style={{ animationDelay: `${(i * 0.09).toFixed(2)}s` }} />)}</div>
              <div className="axi-scr-msg" key={line}>{tx.typing[line]}</div>
            </div>
            <video ref={videoRef} className="axi-video" src="/media/axi-loop.mp4" poster="/media/axi-poster.jpg"
              muted loop playsInline preload="auto" aria-hidden="true" />
            <canvas ref={canvasRef} className="axi-canvas" aria-hidden="true" />
            <div className="axi-shade" aria-hidden="true" />
          </div></div>
        <button type="button" className={`axi-sound${sound ? " on" : ""}`} onClick={toggleSound}
          aria-pressed={sound} data-testid="axi-sound">
          {sound ? "🔊" : "🔇"} <span>{lang === "hu" ? (sound ? "Hang be" : "Hallgasd meg") : lang === "de" ? (sound ? "Ton an" : "Anhören") : (sound ? "Sound on" : "Listen")}</span>
        </button>
        {/* A telefonból kirepülő kártyák: a telefon helyéhez kötve mozognak. */}
        <div className="axi-fly" ref={flyRef} aria-hidden="true">
          {[0, 1, 2].map((k) => (
            <div className="axi-chip" key={k} style={{ animationDelay: `${k * 1.7}s` }}>
              <span className="axi-chip-ico">{tx.chips[k][0]}</span>
              <span className="axi-chip-txt"><b>{tx.chips[k][1]}</b><em>{tx.chips[k][2]}</em></span>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
};
