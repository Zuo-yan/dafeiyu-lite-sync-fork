(function () {
  "use strict";

  const STATES = {
    PLAYING: "PLAYING",
    AUTH_MODAL: "AUTH_MODAL",
    CUTSCENE_JUMP: "CUTSCENE_JUMP",
    CUTSCENE_TUNNEL: "CUTSCENE_TUNNEL",
  };

  const MAX_WATER = 2;
  const JUMP_DURATION = 0.9;
  const TUNNEL_DURATION = 1.6;
  const MOVE_SPEED = 0.175; // 归一化世界宽度每秒

  // 基于 login_bg_courtyard.webp (1600x900) 实测归一化坐标
  const LIQUIDS = {
    water: {
      label: "清水",
      bucket: "#6ae3eb",
      bucketHi: "rgba(232, 254, 255, 0.78)",
      stream: "rgba(104, 224, 238, 0.88)",
      streamHi: "rgba(236, 254, 255, 0.85)",
      ripple: "255, 255, 255",
      hint: "62, 212, 198",
      particle: "116, 214, 232",
    },
    milk: {
      label: "牛奶",
      bucket: "#fbf5ea",
      bucketHi: "rgba(255, 255, 255, 0.92)",
      stream: "rgba(250, 244, 232, 0.95)",
      streamHi: "rgba(255, 255, 255, 0.9)",
      ripple: "176, 142, 108",
      hint: "232, 164, 112",
      particle: "250, 243, 230",
    },
  };

  const TUNNEL_THEMES = {
    water: {
      stops: ["#f2fdff", "#8be4ec", "#2b7fa4", "#123d5a"],
      arch: "218, 248, 255",
      bubbleFill: "rgba(244, 254, 255, 0.72)",
      bubbleStroke: "rgba(116, 214, 232, 0.55)",
      portalMid: "rgba(176, 244, 242, 0.52)",
      fadeRgb: "246, 250, 253",
    },
    milk: {
      stops: ["#fffdf8", "#fdf1de", "#e8c9a4", "#a4785a"],
      arch: "255, 250, 240",
      bubbleFill: "rgba(255, 253, 248, 0.8)",
      bubbleStroke: "rgba(214, 180, 140, 0.55)",
      portalMid: "rgba(255, 236, 206, 0.55)",
      fadeRgb: "255, 251, 244",
    },
  };

  const SCENE = {
    aspect: 1600 / 900,
    well: {
      nx: 0.500,
      ny: 0.516,
      waterRx: 0.063,
      waterRy: 0.036,
      hitNx: 0.500,
      hitNy: 0.558,
      hitRx: 0.098,
      hitRy: 0.096,
      colNx: 0.500,
      colNy: 0.588,
      colRx: 0.088,
      colRy: 0.076,
      spotNx: 0.500,
      spotNy: 0.700,
    },
    ponds: [
      {
        id: "left",
        label: "清泉池",
        liquid: "water",
        nx: 0.165,
        ny: 0.650,
        waveRx: 0.086,
        waveRy: 0.088,
        hitNx: 0.160,
        hitNy: 0.648,
        hitRx: 0.132,
        hitRy: 0.175,
        colNx: 0.160,
        colNy: 0.652,
        colRx: 0.132,
        colRy: 0.168,
        spotNx: 0.316,
        spotNy: 0.660,
        phase: 0,
      },
      {
        id: "right",
        label: "鲜奶池",
        liquid: "milk",
        nx: 0.835,
        ny: 0.650,
        waveRx: 0.086,
        waveRy: 0.088,
        hitNx: 0.840,
        hitNy: 0.648,
        hitRx: 0.132,
        hitRy: 0.175,
        colNx: 0.840,
        colNy: 0.652,
        colRx: 0.132,
        colRy: 0.168,
        spotNx: 0.684,
        spotNy: 0.660,
        phase: 1.7,
      },
    ],
    walkBounds: { minX: 0.075, maxX: 0.925, minY: 0.455, maxY: 0.875 },
    seaBounds: { minX: 0.25, maxX: 0.75, minY: 0.19, maxY: 0.32 },
  };

  const LINES = {
    intro: "往井里倒两桶清水就能进深海工坊；要是两桶都是牛奶……说不定会通往别的地方哦~",
    scoop: {
      water: "咕咚！泉水装满啦，快倒进中间的石井里吧。",
      milk: "咕咚！满满一桶鲜牛奶，快倒进中间的石井里吧。",
    },
    pourOne: "井里满了一半，再去舀一桶吧！",
    pourTwo: {
      water: "魔法古井亮起来了！输入暗号就可以潜下去啦。",
      milk: "奶香古井泛起暖光了！输入暗号去牛奶秘境看看吧~",
      mixed: "清水里混了点牛奶……也能用！输入暗号就可以潜下去啦。",
    },
    needWater: "木桶还是空的呢，先去左边清泉池或右边鲜奶池舀一桶吧~",
    alreadyFull: "井水已经注满啦，点古井或右上角输入暗号就能进入！",
    err400: "暗号还没填呢，先输入访问密码吧！",
    err401: "密码不对哦，这条暗道可不能随便放行！",
    err429: "尝试太多次啦，先歇五分钟再来吧。",
    errNet: "信号被海风吹散了，请再试一次~",
  };

  const $ = (id) => document.getElementById(id);

  const shell = $("login-shell");
  const canvas = $("login-stage");
  const ctx = canvas ? canvas.getContext("2d") : null;
  const drop1 = $("drop-1");
  const drop2 = $("drop-2");
  const waterProgress = $("water-progress");
  const quickLoginBtn = $("quick-login-btn");
  const controlHint = $("control-hint");
  const actionBtn = $("action-btn");
  const authModal = $("auth-modal");
  const authCard = $("auth-card");
  const modalCloseBtn = $("modal-close-btn");
  const loginForm = $("login-form");
  const loginFeedback = $("login-feedback");
  const passwordInput = $("password");
  const loginSubmit = $("login-submit");
  const cutsceneSkip = $("cutscene-skip");

  if (!shell || !canvas || !ctx) return;

  const SPRITE_META = {
    run: { frames: 12, frameW: 183, frameH: 216, minFps: 8.8, maxFps: 14.5, nativeFacing: -1 },
    idle: { frames: 12, frameW: 192, frameH: 216, fps: 3.6, nativeFacing: -1 },
    float: { frames: 12, frameW: 176, frameH: 216, fps: 9.5, nativeFacing: -1 },
  };

  const ASSET_URLS = {
    bg: "/_login/assets/login_bg_courtyard.webp",
    front: "/_login/assets/mascot_front.png",
    back: "/_login/assets/mascot_back.png",
    side: "/_login/assets/mascot_side.png",
    spriteRun: "/_login/assets/sprite_run.webp",
    spriteIdle: "/_login/assets/sprite_idle.webp",
    spriteFloat: "/_login/assets/sprite_float.webp",
  };

  const assets = {
    bg: { img: new Image(), ready: false, loading: false, failed: false },
    front: { img: new Image(), ready: false, loading: false, failed: false },
    back: { img: new Image(), ready: false, loading: false, failed: false },
    side: { img: new Image(), ready: false, loading: false, failed: false },
    spriteRun: { img: new Image(), ready: false, loading: false, failed: false },
    spriteIdle: { img: new Image(), ready: false, loading: false, failed: false },
    spriteFloat: { img: new Image(), ready: false, loading: false, failed: false },
  };

  function getAssetVersionQuery() {
    const v = shell && shell.dataset ? (shell.dataset.assetVersion || "").trim() : "";
    if (v) return `?v=${encodeURIComponent(v)}`;
    const scriptEl = document.querySelector('script[src*="/_login/assets/login.js"]');
    const src = scriptEl ? scriptEl.getAttribute("src") || "" : "";
    const qIdx = src.indexOf("?");
    return qIdx >= 0 ? src.slice(qIdx) : "";
  }

  const assetVersionQuery = getAssetVersionQuery();
  let p1Scheduled = false;

  function scheduleP1BackAsset() {
    if (p1Scheduled) return;
    p1Scheduled = true;
    const run = () => loadAsset("back");
    if (typeof window.requestIdleCallback === "function") {
      window.requestIdleCallback(run, { timeout: 600 });
    } else {
      window.setTimeout(run, 120);
    }
  }

  function preloadTunnelAsset() {
    loadAsset("spriteFloat");
    portalSound.preload();
  }

  function loadAsset(key) {
    const entry = assets[key];
    const url = ASSET_URLS[key];
    if (!entry || !url || entry.ready || entry.loading) return;
    entry.loading = true;
    entry.failed = false;

    entry.img.addEventListener("load", () => {
      entry.ready = true;
      entry.loading = false;
      if (key === "bg") {
        world.bgFade = prefersReducedMotion() ? 1 : 0;
        shell.dataset.bgReady = "true";
      }
      if ((key === "bg" || key === "spriteIdle") && assets.bg.ready && assets.spriteIdle.ready) {
        scheduleP1BackAsset();
      }
    }, { once: true });

    entry.img.addEventListener("error", () => {
      entry.ready = false;
      entry.loading = false;
      entry.failed = true;
      if (key === "spriteIdle" || key === "spriteRun") {
        loadAsset("front");
        loadAsset("side");
        loadAsset("back");
      }
    }, { once: true });

    entry.img.src = url + assetVersionQuery;
  }

  function preloadAssets() {
    // P0：首屏仅立即请求背景图、待机精灵表与跑步精灵表（3 张）
    loadAsset("bg");
    loadAsset("spriteIdle");
    loadAsset("spriteRun");
    window.setTimeout(scheduleP1BackAsset, 1200);
  }

  const world = {
    w: window.innerWidth,
    h: window.innerHeight,
    dpr: 1,
    time: 0,
    state: STATES.PLAYING,
    waterCount: 0,
    carrying: false,
    carryLiquid: null,
    pours: [],
    route: "water",
    submitting: false,
    redirectUrl: "/",
    redirected: false,
    bgFade: 0,
    cam: {
      drawW: 1600,
      drawH: 900,
      offsetX: 0,
      offsetY: 0,
      initialized: false,
    },
    bucket: {
      nx: 0.500 - 0.040,
      ny: 0.785 + 0.010,
      vx: 0,
      vy: 0,
      tilt: 0,
      liftPx: 4,
    },
    player: {
      nx: 0.500,
      ny: 0.785,
      velX: 0,
      velY: 0,
      speedRatio: 0,
      targetNx: null,
      targetNy: null,
      pendingAction: null,
      pose: "front",
      facing: -1, // -1 左, 1 右
      flipScaleX: -1,
      moving: false,
      walkPhase: 0,
      animFrame: 0,
      animKey: "idle",
      lastStepIdx: -1,
      squish: 0,
      dizzyTimer: 0,
      dripTimer: 0,
      pourAnim: null, // { elapsed, duration, fromNx, fromNy }
    },
    bubble: {
      text: LINES.intro,
      timer: 5.5,
    },
    keys: new Set(),
    particles: [],
    ripples: [],
    seaGlints: [],
    petals: [],
    tunnelArches: [],
    tunnelBubbles: [],
    cutsceneElapsed: 0,
    jumpStartNx: 0.5,
    jumpStartNy: 0.75,
  };

  function prefersReducedMotion() {
    return window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  }

  function initAmbientDecor() {
    world.seaGlints = [];
    for (let i = 0; i < 24; i += 1) {
      world.seaGlints.push({
        nx: SCENE.seaBounds.minX + Math.random() * (SCENE.seaBounds.maxX - SCENE.seaBounds.minX),
        ny: SCENE.seaBounds.minY + Math.random() * (SCENE.seaBounds.maxY - SCENE.seaBounds.minY),
        phase: Math.random() * Math.PI * 2,
        speed: 1.8 + Math.random() * 2.2,
        size: 1.6 + Math.random() * 2.4,
      });
    }
    world.petals = [];
    for (let i = 0; i < 22; i += 1) {
      world.petals.push({
        nx: Math.random(),
        ny: Math.random(),
        speedY: 0.014 + Math.random() * 0.016,
        speedX: 0.008 + Math.random() * 0.012,
        phase: Math.random() * Math.PI * 2,
        r: 2.2 + Math.random() * 2.5,
        pink: i % 3 === 0,
      });
    }
    world.tunnelArches = [];
    for (let i = 0; i < 10; i += 1) {
      world.tunnelArches.push({ z: i / 10 });
    }
    world.tunnelBubbles = [];
    for (let i = 0; i < 42; i += 1) {
      world.tunnelBubbles.push({
        angle: Math.random() * Math.PI * 2,
        dist: 0.16 + Math.random() * 0.82,
        z: Math.random(),
        r: 2.5 + Math.random() * 5.5,
        speed: 0.55 + Math.random() * 0.75,
      });
    }
  }

  function computeLayoutMetrics() {
    const w = world.w;
    const h = world.h;
    let drawW;
    let drawH;
    let minOffsetX;
    let maxOffsetX;
    let offsetY;

    if (w / h >= SCENE.aspect) {
      drawW = w;
      drawH = w / SCENE.aspect;
      minOffsetX = 0;
      maxOffsetX = 0;
      offsetY = Math.max(h - drawH, Math.min(0, (h - drawH) * 0.52));
    } else {
      drawH = h;
      drawW = h * SCENE.aspect;
      offsetY = 0;
      minOffsetX = w - drawW;
      maxOffsetX = 0;
    }

    return { drawW, drawH, minOffsetX, maxOffsetX, offsetY };
  }

  function updateCamera(dt, immediate) {
    const m = computeLayoutMetrics();
    world.cam.drawW = m.drawW;
    world.cam.drawH = m.drawH;
    world.cam.offsetY = m.offsetY;

    let targetOffsetX;
    if (m.maxOffsetX - m.minOffsetX <= 4) {
      targetOffsetX = (world.w - m.drawW) * 0.5;
    } else if (world.w >= 1180) {
      // 宽桌面端固定居中以同时完整呈现左右两口潮汐泉池
      targetOffsetX = (world.w - m.drawW) * 0.5;
    } else {
      // 窄屏/移动端：RPG 平滑阻尼跟随角色位置
      const desired = world.w * 0.5 - world.player.nx * m.drawW;
      targetOffsetX = Math.max(m.minOffsetX, Math.min(m.maxOffsetX, desired));
    }

    if (immediate || !world.cam.initialized) {
      world.cam.offsetX = targetOffsetX;
      world.cam.initialized = true;
    } else {
      const k = 1 - Math.exp(-8.0 * dt);
      world.cam.offsetX += (targetOffsetX - world.cam.offsetX) * k;
    }
  }

  function resizeStage() {
    const w = Math.max(320, window.innerWidth);
    const h = Math.max(420, window.innerHeight);
    const dpr = Math.min(window.devicePixelRatio || 1, 2);

    world.w = w;
    world.h = h;
    world.dpr = dpr;

    canvas.width = Math.round(w * dpr);
    canvas.height = Math.round(h * dpr);
    canvas.style.width = `${w}px`;
    canvas.style.height = `${h}px`;

    updateCamera(0, true);
  }

  function worldToScreen(nx, ny) {
    return {
      x: world.cam.offsetX + nx * world.cam.drawW,
      y: world.cam.offsetY + ny * world.cam.drawH,
    };
  }

  function screenToWorld(sx, sy) {
    return {
      nx: (sx - world.cam.offsetX) / Math.max(1, world.cam.drawW),
      ny: (sy - world.cam.offsetY) / Math.max(1, world.cam.drawH),
    };
  }

  function resolvePlayerCollisions() {
    const p = world.player;
    const b = SCENE.walkBounds;
    p.nx = Math.max(b.minX, Math.min(b.maxX, p.nx));
    p.ny = Math.max(b.minY, Math.min(b.maxY, p.ny));

    const colliders = [
      { cx: SCENE.well.colNx, cy: SCENE.well.colNy, rx: SCENE.well.colRx, ry: SCENE.well.colRy },
      ...SCENE.ponds.map((pd) => ({ cx: pd.colNx, cy: pd.colNy, rx: pd.colRx, ry: pd.colRy })),
    ];

    for (let i = 0; i < colliders.length; i += 1) {
      const c = colliders[i];
      const dx = (p.nx - c.cx) / c.rx;
      const dy = (p.ny - c.cy) / c.ry;
      const d = Math.hypot(dx, dy);
      if (d < 1) {
        const len = d || 1;
        const ux = d === 0 ? 0 : dx / len;
        const uy = d === 0 ? 1 : dy / len;
        p.nx = c.cx + ux * c.rx * 1.01;
        p.ny = c.cy + uy * c.ry * 1.01;
      }
    }
  }

  const portalSound = (() => {
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    let audioCtx = null;
    let buffer = null;
    let loadingPromise = null;

    function ensureContext() {
      if (!AudioCtx) return null;
      if (!audioCtx) {
        try {
          audioCtx = new AudioCtx();
        } catch (_err) {
          audioCtx = null;
        }
      }
      return audioCtx;
    }

    function unlock() {
      const ctxAudio = ensureContext();
      if (!ctxAudio) return;
      if (ctxAudio.state === "suspended") {
        try {
          const res = ctxAudio.resume();
          if (res && typeof res.catch === "function") res.catch(() => {});
        } catch (_err) {}
      }
    }

    function preload() {
      const ctxAudio = ensureContext();
      if (!ctxAudio) return Promise.resolve(null);
      if (buffer) return Promise.resolve(buffer);
      if (loadingPromise) return loadingPromise;

      loadingPromise = fetch("/_login/assets/portal_whoosh.mp3" + assetVersionQuery, {
        credentials: "same-origin",
      })
        .then((resp) => (resp.ok ? resp.arrayBuffer() : null))
        .then((arrBuf) => {
          if (!arrBuf) {
            loadingPromise = null;
            return null;
          }
          return new Promise((resolve) => {
            try {
              ctxAudio.decodeAudioData(
                arrBuf,
                (decoded) => {
                  buffer = decoded;
                  resolve(decoded);
                },
                () => {
                  loadingPromise = null;
                  resolve(null);
                }
              );
            } catch (_err) {
              loadingPromise = null;
              resolve(null);
            }
          });
        })
        .catch(() => {
          loadingPromise = null;
          return null;
        });

      return loadingPromise;
    }

    function playDecoded(decoded) {
      const ctxAudio = ensureContext();
      if (!ctxAudio || !decoded) return;
      try {
        if (ctxAudio.state === "suspended") {
          const res = ctxAudio.resume();
          if (res && typeof res.catch === "function") res.catch(() => {});
        }
        const src = ctxAudio.createBufferSource();
        src.buffer = decoded;
        const gain = ctxAudio.createGain();
        gain.gain.value = 0.55;
        src.connect(gain);
        gain.connect(ctxAudio.destination);
        src.start(0);
      } catch (_err) {}
    }

    function play() {
      if (buffer) {
        playDecoded(buffer);
        return;
      }
      preload().then((decoded) => {
        if (
          decoded &&
          (world.state === STATES.CUTSCENE_JUMP || world.state === STATES.CUTSCENE_TUNNEL)
        ) {
          playDecoded(decoded);
        }
      });
    }

    return { unlock, preload, play };
  })();

  function wellTint() {
    if (world.pours.length === 0) return null;
    const hasWater = world.pours.includes("water");
    const hasMilk = world.pours.includes("milk");
    if (hasMilk && !hasWater) return "milk";
    if (hasWater && !hasMilk) return "water";
    return "mixed";
  }

  function loginRoute() {
    return world.pours.length >= MAX_WATER && world.pours.every((p) => p === "milk")
      ? "milk"
      : "water";
  }

  function say(text, duration) {
    world.bubble.text = text;
    world.bubble.timer = duration || 3.8;
  }

  function syncDomState() {
    shell.dataset.state = world.state;
    shell.dataset.water = String(world.waterCount);
    shell.dataset.carrying = world.carrying ? "true" : "false";
    shell.dataset.carryLiquid = world.carryLiquid || "";
    shell.dataset.wellTint = wellTint() || "";
    shell.dataset.route = loginRoute();

    if (waterProgress) {
      waterProgress.textContent = `${world.waterCount}/${MAX_WATER}`;
    }
    if (drop1) {
      drop1.classList.toggle("filled", world.waterCount >= 1);
      drop1.dataset.liquid = world.pours[0] || "";
    }
    if (drop2) {
      drop2.classList.toggle("filled", world.waterCount >= 2);
      drop2.dataset.liquid = world.pours[1] || "";
    }

    const isCutscene = world.state === STATES.CUTSCENE_JUMP || world.state === STATES.CUTSCENE_TUNNEL;
    if (cutsceneSkip) {
      cutsceneSkip.hidden = !isCutscene;
    }
    if (authModal) {
      authModal.setAttribute("aria-hidden", String(world.state !== STATES.AUTH_MODAL));
    }

    updateActionHintAndButton();
  }

  function setState(nextState) {
    world.state = nextState;
    if (nextState !== STATES.PLAYING) {
      world.keys.clear();
      world.player.velX = 0;
      world.player.velY = 0;
      world.player.speedRatio = 0;
      world.player.targetNx = null;
      world.player.targetNy = null;
      world.player.pendingAction = null;
      world.player.moving = false;
    }
    syncDomState();
    if (nextState === STATES.AUTH_MODAL && passwordInput) {
      window.setTimeout(() => {
        if (world.state === STATES.AUTH_MODAL) {
          passwordInput.focus();
        }
      }, 60);
    }
  }

  function openAuthModal() {
    if (world.state === STATES.CUTSCENE_JUMP || world.state === STATES.CUTSCENE_TUNNEL) return;
    preloadTunnelAsset();
    const sub = document.querySelector(".auth-sub");
    if (sub) {
      if (world.waterCount >= MAX_WATER) {
        sub.textContent = wellTint() === "milk"
          ? "牛奶古井泛起暖光，输入访问暗号前往牛奶秘境。"
          : "井水已满，输入访问暗号后潜入大肥鱼工作台。";
      } else {
        sub.textContent = "快捷验证通道，输入访问暗号即可直达大肥鱼工作台。";
      }
    }
    setState(STATES.AUTH_MODAL);
  }

  function closeAuthModal() {
    if (world.state !== STATES.AUTH_MODAL || world.submitting) return;
    setState(STATES.PLAYING);
  }

  function spawnSplashWorld(nx, ny, count, tone) {
    for (let i = 0; i < count; i += 1) {
      const ang = -Math.PI + Math.random() * Math.PI * 2;
      const spd = 0.05 + Math.random() * 0.14;
      world.particles.push({
        nx,
        ny,
        vx: Math.cos(ang) * spd,
        vy: Math.sin(ang) * spd * 0.7 - 0.10,
        gravity: 0.42,
        r: 2.2 + Math.random() * 3.2,
        life: 0,
        maxLife: 0.45 + Math.random() * 0.35,
        tone: tone || "water",
      });
    }
  }

  function spawnRippleWorld(nx, ny, maxR, glow) {
    world.ripples.push({
      nx,
      ny,
      nr: 0.008,
      maxNr: maxR || 0.05,
      life: 0,
      maxLife: 0.72,
      glow: Boolean(glow),
    });
  }

  function nearestPondInfo() {
    let best = null;
    SCENE.ponds.forEach((pd, idx) => {
      const dx = (world.player.nx - pd.nx) / (pd.colRx + 0.055);
      const dy = (world.player.ny - pd.ny) / (pd.colRy + 0.060);
      const norm = Math.hypot(dx, dy);
      if (!best || norm < best.norm) {
        best = { pond: pd, index: idx, norm };
      }
    });
    return best;
  }

  function isNearWell() {
    const dx = (world.player.nx - SCENE.well.colNx) / (SCENE.well.colRx + 0.065);
    const dy = (world.player.ny - SCENE.well.colNy) / (SCENE.well.colRy + 0.075);
    return Math.hypot(dx, dy) <= 1.0;
  }

  function updateActionHintAndButton() {
    if (!actionBtn || !controlHint) return;
    if (world.state !== STATES.PLAYING) {
      actionBtn.hidden = true;
      return;
    }

    const pondInfo = nearestPondInfo();
    const nearPond = pondInfo && pondInfo.norm <= 1.0;
    const nearWell = isNearWell();

    if (world.waterCount >= MAX_WATER) {
      if (nearWell) {
        actionBtn.textContent = "输入暗号下井";
        actionBtn.dataset.action = "open-modal";
        actionBtn.hidden = false;
      } else {
        actionBtn.textContent = "前往古井输入暗号";
        actionBtn.dataset.action = "goto-well";
        actionBtn.hidden = false;
      }
      controlHint.textContent = "古井已注满！点击中央石井或按 Space 开启暗道验证";
      return;
    }

    if (world.carrying) {
      const carryPal = LIQUIDS[world.carryLiquid] || LIQUIDS.water;
      if (nearWell) {
        actionBtn.textContent = "倒入古井";
        actionBtn.dataset.action = "pour";
        actionBtn.hidden = false;
        controlHint.textContent = `按 Space / E 或点击按钮，将${carryPal.label}倒入古井`;
      } else {
        actionBtn.textContent = "前往中央古井";
        actionBtn.dataset.action = "goto-well";
        actionBtn.hidden = world.w >= 760;
        controlHint.textContent = `已提满${carryPal.label}，前往中央古井倒进去吧`;
      }
    } else if (nearPond) {
      const pond = pondInfo.pond;
      const liq = LIQUIDS[pond.liquid] || LIQUIDS.water;
      actionBtn.textContent = `舀一桶${liq.label}`;
      actionBtn.dataset.action = "scoop";
      actionBtn.hidden = false;
      controlHint.textContent = `按 Space / E 或点击按钮，从${pond.label}舀${liq.label}`;
    } else {
      const targetPond = world.player.nx <= 0.5 ? SCENE.ponds[0] : SCENE.ponds[1];
      const targetLiq = LIQUIDS[targetPond.liquid] || LIQUIDS.water;
      actionBtn.textContent = `去${targetPond.label}舀${targetLiq.label}`;
      actionBtn.dataset.action = `goto-pond-${targetPond.id}`;
      actionBtn.hidden = world.w >= 760;
      controlHint.textContent = world.w < 640
        ? "点击左右泉池舀水或牛奶，再点中央古井"
        : "WASD / 方向键移动，Space / E 舀取与倾倒，或点击左右池与古井";
    }
  }

  function executeScoop(pond) {
    if (world.waterCount >= MAX_WATER) {
      say(LINES.alreadyFull, 3.2);
      return;
    }
    const liquid = pond.liquid || "water";
    world.carrying = true;
    world.carryLiquid = liquid;
    world.player.squish = 1;
    spawnSplashWorld(pond.nx, pond.ny, 14, liquid);
    spawnRippleWorld(pond.nx, pond.ny, 0.085, false);
    say(LINES.scoop[liquid] || LINES.scoop.water, 3.6);
    syncDomState();
  }

  function beginPourSequence() {
    if (world.waterCount >= MAX_WATER) {
      openAuthModal();
      return;
    }
    if (!world.carrying) {
      say(LINES.needWater, 3.2);
      return;
    }
    if (world.player.pourAnim) return;

    const p = world.player;
    const fromBelow = p.ny > SCENE.well.colNy;
    const wellDir = Math.abs(SCENE.well.nx - p.nx) < 0.01 ? p.facing : (SCENE.well.nx >= p.nx ? 1 : -1);
    p.facing = wellDir;
    if (fromBelow) loadAsset("back");

    // 启动 0.48s 倒水倾泻演出（南侧背对镜头向井倒水，北/上侧面向井口与镜头倒水）
    p.pourAnim = {
      elapsed: 0,
      duration: 0.48,
      fromNx: p.nx,
      fromNy: p.ny,
      fromBelow,
      wellDir,
      liquid: world.carryLiquid || "water",
      completed: false,
    };
    p.squish = 0.85;
  }

  function completePourSequence() {
    const pouredLiquid = (world.player.pourAnim && world.player.pourAnim.liquid) || world.carryLiquid || "water";
    world.carrying = false;
    world.carryLiquid = null;
    world.pours.push(pouredLiquid);
    world.waterCount = Math.min(MAX_WATER, world.pours.length);
    world.player.squish = 1;
    spawnSplashWorld(SCENE.well.nx, SCENE.well.ny, 22, pouredLiquid === "milk" ? "milk" : "glow");
    spawnRippleWorld(SCENE.well.nx, SCENE.well.ny, 0.095, true);

    if (world.waterCount === 1) {
      preloadTunnelAsset();
      say(LINES.pourOne, 3.8);
      syncDomState();
    } else {
      preloadTunnelAsset();
      const tint = wellTint() || "water";
      say(LINES.pourTwo[tint] || LINES.pourTwo.water, 4.2);
      syncDomState();
      window.setTimeout(() => {
        if (world.state === STATES.PLAYING && world.waterCount >= MAX_WATER) {
          openAuthModal();
        }
      }, 480);
    }
  }

  function triggerContextInteraction() {
    if (world.state !== STATES.PLAYING || world.player.pourAnim) return;
    const nearWell = isNearWell();
    const pondInfo = nearestPondInfo();
    const nearPond = pondInfo && pondInfo.norm <= 1.0;

    if (world.waterCount >= MAX_WATER && nearWell) {
      openAuthModal();
      return;
    }
    if (world.carrying && nearWell) {
      beginPourSequence();
      return;
    }
    if (!world.carrying && nearPond) {
      executeScoop(pondInfo.pond);
      return;
    }
    if (!world.carrying && nearWell) {
      say(LINES.needWater, 3.2);
      return;
    }
    if (world.carrying && nearPond) {
      say("桶已经满啦，快去中间的石井倒进去吧~", 3.0);
    }
  }

  function wellInteractSpot() {
    const dx = world.player.nx - SCENE.well.colNx;
    const dy = world.player.ny - SCENE.well.colNy;
    const len = Math.hypot(dx, dy) || 1;
    let ux = dx / len;
    let uy = dy / len;
    if (Math.abs(dx) < 0.03 && Math.abs(dy) < 0.03) {
      ux = 0;
      uy = 1;
    }
    return {
      nx: SCENE.well.colNx + ux * (SCENE.well.colRx + 0.028),
      ny: SCENE.well.colNy + uy * (SCENE.well.colRy + 0.032),
    };
  }

  function navigateToPond(pondIndex) {
    const pd = SCENE.ponds[pondIndex];
    world.player.targetNx = pd.spotNx;
    world.player.targetNy = pd.spotNy;
    world.player.pendingAction = { type: "scoop", pondIndex };
    spawnRippleWorld(pd.nx, pd.ny, 0.075, false);
  }

  function navigateToWell() {
    const spot = wellInteractSpot();
    world.player.targetNx = spot.nx;
    world.player.targetNy = spot.ny;
    world.player.pendingAction = { type: world.waterCount >= MAX_WATER ? "open-modal" : "pour" };
    spawnRippleWorld(SCENE.well.nx, SCENE.well.ny, 0.07, true);
  }

  function handleCanvasPointerDown(ev) {
    portalSound.unlock();
    if (world.state === STATES.CUTSCENE_JUMP || world.state === STATES.CUTSCENE_TUNNEL) {
      finishRedirect();
      return;
    }
    if (world.state !== STATES.PLAYING) return;

    const rect = canvas.getBoundingClientRect();
    const sx = ev.clientX - rect.left;
    const sy = ev.clientY - rect.top;

    // 窄屏端若点击左右屏幕边缘引导牌，直接寻路到对应泉池
    if (world.w < 760 && world.cam.drawW > world.w + 8) {
      if (sx <= 52 && sy > 90 && sy < world.h - 90 && world.cam.offsetX < -10) {
        navigateToPond(0);
        return;
      }
      if (sx >= world.w - 52 && sy > 90 && sy < world.h - 90 && world.cam.offsetX > world.w - world.cam.drawW + 10) {
        navigateToPond(1);
        return;
      }
    }

    const pt = screenToWorld(sx, sy);

    // 1. 判定点击中央古井
    const wellDist = Math.hypot(
      (pt.nx - SCENE.well.hitNx) / SCENE.well.hitRx,
      (pt.ny - SCENE.well.hitNy) / SCENE.well.hitRy
    );
    if (wellDist <= 1.08) {
      if (world.waterCount >= MAX_WATER && isNearWell()) {
        openAuthModal();
      } else {
        navigateToWell();
      }
      return;
    }

    // 2. 判定点击左右潮汐泉池
    for (let i = 0; i < SCENE.ponds.length; i += 1) {
      const pd = SCENE.ponds[i];
      const d = Math.hypot((pt.nx - pd.hitNx) / pd.hitRx, (pt.ny - pd.hitNy) / pd.hitRy);
      if (d <= 1.06) {
        navigateToPond(i);
        return;
      }
    }

    // 3. 点击空地走过去
    world.player.targetNx = Math.max(SCENE.walkBounds.minX, Math.min(SCENE.walkBounds.maxX, pt.nx));
    world.player.targetNy = Math.max(SCENE.walkBounds.minY, Math.min(SCENE.walkBounds.maxY, pt.ny));
    world.player.pendingAction = null;
    spawnRippleWorld(pt.nx, pt.ny, 0.032, false);
  }

  function showFormError(message) {
    if (loginFeedback) {
      loginFeedback.textContent = message;
      loginFeedback.hidden = false;
    }
    if (authCard) {
      authCard.classList.remove("shake");
      void authCard.offsetWidth;
      authCard.classList.add("shake");
    }
    world.player.dizzyTimer = 1.8;
  }

  function clearFormError() {
    if (loginFeedback) {
      loginFeedback.textContent = "";
      loginFeedback.hidden = true;
    }
  }

  function finishRedirect() {
    if (world.redirected) return;
    world.redirected = true;
    window.location.replace(world.redirectUrl || "/");
  }

  function startSuccessCutscene(redirectUrl, routeName) {
    world.redirectUrl = redirectUrl || "/";
    world.route = routeName || loginRoute();
    if (prefersReducedMotion()) {
      finishRedirect();
      return;
    }
    preloadTunnelAsset();
    portalSound.play();
    world.cutsceneElapsed = 0;
    world.jumpStartNx = world.player.nx;
    world.jumpStartNy = world.player.ny;
    world.carrying = false;
    world.carryLiquid = null;
    world.player.pourAnim = null;
    world.bubble.timer = 0;
    setState(STATES.CUTSCENE_JUMP);
    spawnSplashWorld(
      world.player.nx,
      world.player.ny,
      12,
      world.route === "milk" ? "milk" : "water"
    );
  }

  async function handleFormSubmit(ev) {
    ev.preventDefault();
    portalSound.unlock();
    if (world.submitting) return;

    const rawPassword = passwordInput ? passwordInput.value : "";
    if (!rawPassword) {
      showFormError("请输入访问密码。");
      say(LINES.err400, 3.6);
      if (passwordInput) passwordInput.focus();
      return;
    }

    world.submitting = true;
    clearFormError();
    if (loginSubmit) loginSubmit.disabled = true;

    try {
      const selectedRoute = loginRoute();
      const body = new URLSearchParams({ password: rawPassword, route: selectedRoute }).toString();
      const resp = await fetch("/_login", {
        method: "POST",
        credentials: "same-origin",
        headers: {
          Accept: "application/json",
          "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
        },
        body,
      });

      let payload = null;
      try {
        payload = await resp.json();
      } catch (_err) {
        payload = null;
      }

      if (resp.ok && payload && payload.ok) {
        startSuccessCutscene(payload.redirect || "/", payload.route || selectedRoute);
        return;
      }

      const errorText =
        (payload && typeof payload.error === "string" && payload.error) ||
        (resp.status === 429
          ? "尝试次数过多，请五分钟后再试。"
          : resp.status === 400
            ? "请输入访问密码。"
            : "密码错误。");

      showFormError(errorText);
      if (resp.status === 429) say(LINES.err429, 4.2);
      else if (resp.status === 400) say(LINES.err400, 3.8);
      else say(LINES.err401, 3.8);

      if (passwordInput) {
        passwordInput.focus();
        passwordInput.select();
      }
    } catch (_err) {
      showFormError("网络请求异常，请重试。");
      say(LINES.errNet, 3.8);
    } finally {
      world.submitting = false;
      if (loginSubmit) loginSubmit.disabled = false;
    }
  }

  /* ==================== 更新循环 ==================== */
  function updatePoseFromVelocity(vx, vy) {
    const p = world.player;
    if (Math.abs(vx) >= Math.abs(vy) * 0.72) {
      p.pose = "side";
      p.facing = vx >= 0 ? 1 : -1;
    } else if (vy < 0) {
      p.pose = "back";
    } else {
      p.pose = "front";
    }
  }

  function spawnFootstepParticles() {
    const p = world.player;
    for (let i = 0; i < 2; i += 1) {
      world.particles.push({
        nx: p.nx + (Math.random() - 0.5) * 0.014,
        ny: p.ny + 0.002,
        vx: -p.velX * 0.18 + (Math.random() - 0.5) * 0.018,
        vy: -0.014 - Math.random() * 0.016,
        gravity: 0.06,
        r: 1.8 + Math.random() * 1.5,
        life: 0,
        maxLife: 0.34 + Math.random() * 0.14,
        tone: i === 0 ? "glow" : "mist",
      });
    }
  }

  function updatePlaying(dt) {
    const p = world.player;

    if (p.pourAnim) {
      p.pourAnim.elapsed += dt;
      p.velX = 0;
      p.velY = 0;
      p.speedRatio = 0;
      p.moving = false;
      p.pose = p.pourAnim.fromBelow ? "back" : "front";
      if (!p.pourAnim.fromBelow) {
        p.animFrame = (p.animFrame + dt * SPRITE_META.idle.fps) % SPRITE_META.idle.frames;
        const flipBlend = 1 - Math.exp(-22 * dt);
        p.flipScaleX += (p.facing - p.flipScaleX) * flipBlend;
      }
      if (!p.pourAnim.completed && p.pourAnim.elapsed >= p.pourAnim.duration * 0.7) {
        p.pourAnim.completed = true;
        completePourSequence();
      }
      if (p.pourAnim.elapsed >= p.pourAnim.duration) {
        p.pourAnim = null;
        p.pose = "front";
      }
      updateCamera(dt, false);
      return;
    }

    let inputX = 0;
    let inputY = 0;

    if (world.keys.has("KeyW") || world.keys.has("ArrowUp")) inputY -= 1;
    if (world.keys.has("KeyS") || world.keys.has("ArrowDown")) inputY += 1;
    if (world.keys.has("KeyA") || world.keys.has("ArrowLeft")) inputX -= 1;
    if (world.keys.has("KeyD") || world.keys.has("ArrowRight")) inputX += 1;

    let desiredVx = 0;
    let desiredVy = 0;
    let activeMove = false;
    const moveSpeed = world.carrying ? MOVE_SPEED * 0.92 : MOVE_SPEED;

    if (inputX !== 0 || inputY !== 0) {
      p.targetNx = null;
      p.targetNy = null;
      p.pendingAction = null;
      const len = Math.hypot(inputX, inputY);
      desiredVx = (inputX / len) * moveSpeed;
      desiredVy = (inputY / len) * moveSpeed;
      activeMove = true;
    } else if (p.targetNx !== null && p.targetNy !== null) {
      const dx = p.targetNx - p.nx;
      const dy = (p.targetNy - p.ny) / SCENE.aspect;
      const dist = Math.hypot(dx, dy);
      const action = p.pendingAction;
      let exactSnap = dist <= 0.014;
      let arrived = exactSnap;
      if (!arrived && action && action.type === "scoop") {
        const pd = SCENE.ponds[action.pondIndex];
        const pdNorm = Math.hypot((p.nx - pd.nx) / (pd.colRx + 0.055), (p.ny - pd.ny) / (pd.colRy + 0.060));
        if (pdNorm <= 0.96) arrived = true;
      } else if (!arrived && action && (action.type === "pour" || action.type === "open-modal")) {
        if (isNearWell() && dist <= 0.055) arrived = true;
      }
      if (arrived) {
        if (exactSnap) {
          p.nx = p.targetNx;
          p.ny = p.targetNy;
        }
        p.velX = 0;
        p.velY = 0;
        p.speedRatio = 0;
        p.targetNx = null;
        p.targetNy = null;
        p.moving = false;
        p.pose = "front";
        p.pendingAction = null;
        if (action) {
          if (action.type === "scoop") {
            p.facing = SCENE.ponds[action.pondIndex].nx >= p.nx ? 1 : -1;
            executeScoop(SCENE.ponds[action.pondIndex]);
          } else if (action.type === "pour") {
            p.facing = SCENE.well.nx >= p.nx ? 1 : -1;
            beginPourSequence();
          } else if (action.type === "open-modal") {
            p.facing = SCENE.well.nx >= p.nx ? 1 : -1;
            openAuthModal();
          }
        }
      } else {
        const ux = dx / dist;
        const uy = dy / dist;
        const approachScale = Math.min(1, dist / 0.045);
        const targetSpeed = moveSpeed * (0.45 + 0.7 * approachScale);
        desiredVx = ux * targetSpeed;
        desiredVy = uy * targetSpeed;
        activeMove = true;
      }
    }

    // 指数阻尼加减速：柔和起步、松手自然刹停
    const dampRate = activeMove ? 15 : 13;
    const blend = 1 - Math.exp(-dampRate * dt);
    p.velX += (desiredVx - p.velX) * blend;
    p.velY += (desiredVy - p.velY) * blend;

    let speed = Math.hypot(p.velX, p.velY);
    if (!activeMove && speed < 0.008) {
      p.velX = 0;
      p.velY = 0;
      speed = 0;
    }

    p.speedRatio = Math.min(1, speed / (MOVE_SPEED * 1.02));
    p.moving = p.speedRatio > 0.08;

    if (speed > 0.001) {
      p.nx += p.velX * dt;
      p.ny += p.velY * dt * SCENE.aspect;
      if (Math.abs(p.velX) > 0.015) {
        p.facing = p.velX > 0 ? 1 : -1;
      }
      updatePoseFromVelocity(p.velX / speed, p.velY / speed);
    } else {
      p.pose = "front";
    }

    // 平滑翻面过渡，消除转向闪切
    const flipBlend = 1 - Math.exp(-22 * dt);
    p.flipScaleX += (p.facing - p.flipScaleX) * flipBlend;

    resolvePlayerCollisions();
    updateCamera(dt, false);

    // 同步精灵表帧率与落脚微光粒子
    const nextAnimKey = p.moving ? "run" : "idle";
    if (p.animKey !== nextAnimKey) {
      p.animKey = nextAnimKey;
      p.animFrame = 0;
      p.lastStepIdx = -1;
    }

    if (p.moving) {
      const runMeta = SPRITE_META.run;
      const runFps = runMeta.minFps + (runMeta.maxFps - runMeta.minFps) * p.speedRatio;
      p.animFrame = (p.animFrame + dt * runFps) % runMeta.frames;
      if (assets.spriteRun.ready) {
        p.walkPhase = (p.animFrame / runMeta.frames) * Math.PI * 4;
      } else {
        p.walkPhase += dt * (8 + 5 * p.speedRatio);
      }
      const frameIdx = Math.floor(p.animFrame);
      if ((frameIdx === 2 || frameIdx === 8) && p.lastStepIdx !== frameIdx) {
        p.lastStepIdx = frameIdx;
        spawnFootstepParticles();
      }
    } else {
      const idleMeta = SPRITE_META.idle;
      p.animFrame = (p.animFrame + dt * idleMeta.fps) % idleMeta.frames;
      p.walkPhase *= Math.exp(-10 * dt);
    }

    if (world.carrying) {
      p.dripTimer += dt;
      if (p.dripTimer >= 0.38) {
        p.dripTimer = 0;
        world.particles.push({
          nx: world.bucket.nx + (Math.random() - 0.5) * 0.008,
          ny: world.bucket.ny - 0.014,
          vx: (Math.random() - 0.5) * 0.012,
          vy: 0.018,
          gravity: 0.16,
          r: 2.2,
          life: 0,
          maxLife: 0.42,
          tone: world.carryLiquid === "milk" ? "milk" : "glow",
        });
      }
    }

    updateActionHintAndButton();
  }

  function updateBucket(dt) {
    const p = world.player;
    const b = world.bucket;
    let tx;
    let ty;
    let targetLift;

    if (p.pourAnim) {
      if (p.pourAnim.fromBelow) {
        tx = SCENE.well.nx - p.pourAnim.wellDir * 0.050;
        ty = SCENE.well.ny + 0.042;
        targetLift = 18;
      } else {
        const sideSign = p.nx >= SCENE.well.nx ? 1 : -1;
        tx = SCENE.well.nx + sideSign * 0.036;
        ty = SCENE.well.ny + 0.016;
        targetLift = 14;
      }
    } else if (p.moving) {
      tx = p.nx - p.facing * 0.042;
      ty = p.ny + 0.010;
      targetLift = 6 + Math.sin(p.walkPhase) * 2.5;
    } else {
      tx = p.nx + p.facing * 0.040;
      ty = p.ny + 0.010;
      targetLift = 4 + Math.sin(world.time * 3.1) * 3.2;
    }

    tx = Math.max(0.04, Math.min(0.96, tx));
    ty = Math.max(0.42, Math.min(0.90, ty));

    const stiffness = p.pourAnim ? 92 : (world.carrying ? 34 : 48);
    const damping = p.pourAnim ? 14 : (world.carrying ? 8.2 : 9.6);
    const ax = (tx - b.nx) * stiffness - b.vx * damping;
    const ay = (ty - b.ny) * stiffness - b.vy * damping;
    b.vx += ax * dt;
    b.vy += ay * dt;
    b.nx += b.vx * dt;
    b.ny += b.vy * dt;
    b.liftPx += (targetLift - b.liftPx) * (1 - Math.exp(-12 * dt));

    let targetTilt;
    if (p.pourAnim) {
      const pourSign = SCENE.well.nx >= b.nx ? 1 : -1;
      targetTilt = pourSign * 0.92 * Math.sin((p.pourAnim.elapsed / p.pourAnim.duration) * Math.PI);
    } else {
      targetTilt = Math.max(-0.32, Math.min(0.32, -b.vx * 1.45));
    }
    b.tilt += (targetTilt - b.tilt) * (1 - Math.exp(-14 * dt));
  }

  function updateParticles(dt) {
    for (let i = world.particles.length - 1; i >= 0; i -= 1) {
      const pt = world.particles[i];
      pt.life += dt;
      if (pt.life >= pt.maxLife) {
        world.particles.splice(i, 1);
        continue;
      }
      pt.vy += pt.gravity * dt;
      pt.nx += pt.vx * dt;
      pt.ny += pt.vy * dt * SCENE.aspect;
    }

    for (let i = world.ripples.length - 1; i >= 0; i -= 1) {
      const rp = world.ripples[i];
      rp.life += dt;
      if (rp.life >= rp.maxLife) {
        world.ripples.splice(i, 1);
        continue;
      }
      const t = rp.life / rp.maxLife;
      rp.nr = 0.006 + (rp.maxNr - 0.006) * (1 - Math.pow(1 - t, 2));
    }

    world.petals.forEach((pt) => {
      pt.ny += pt.speedY * dt;
      pt.nx += Math.sin(world.time * 1.4 + pt.phase) * pt.speedX * dt;
      if (pt.ny > 1.04) {
        pt.ny = -0.04;
        pt.nx = Math.random();
      }
    });
  }

  function updateCutscene(dt) {
    world.cutsceneElapsed += dt;
    if (world.state === STATES.CUTSCENE_JUMP) {
      if (world.cutsceneElapsed >= JUMP_DURATION) {
        spawnSplashWorld(SCENE.well.nx, SCENE.well.ny, 28, world.route === "milk" ? "milk" : "glow");
        setState(STATES.CUTSCENE_TUNNEL);
        world.cutsceneElapsed = 0;
      }
    } else if (world.state === STATES.CUTSCENE_TUNNEL) {
      world.tunnelArches.forEach((a) => {
        a.z -= dt * 1.1;
        if (a.z <= 0) a.z += 1;
      });
      world.tunnelBubbles.forEach((b) => {
        b.z -= dt * b.speed;
        if (b.z <= 0.05) {
          b.z = 1;
          b.angle = Math.random() * Math.PI * 2;
        }
      });
      if (world.cutsceneElapsed >= TUNNEL_DURATION) {
        finishRedirect();
      }
    }
  }

  function step(dt) {
    world.time += dt;
    if (assets.bg.ready && world.bgFade < 1) {
      world.bgFade = Math.min(1, world.bgFade + dt / 0.28);
    }
    if (world.bubble.timer > 0) world.bubble.timer = Math.max(0, world.bubble.timer - dt);
    if (world.player.squish > 0) world.player.squish = Math.max(0, world.player.squish - dt * 3.2);
    if (world.player.dizzyTimer > 0) world.player.dizzyTimer = Math.max(0, world.player.dizzyTimer - dt);

    if (world.state === STATES.PLAYING) {
      updatePlaying(dt);
      updateBucket(dt);
    } else if (world.state === STATES.AUTH_MODAL) {
      const p = world.player;
      if (p.animKey !== "idle") {
        p.animKey = "idle";
        p.animFrame = 0;
      }
      p.animFrame = (p.animFrame + dt * SPRITE_META.idle.fps) % SPRITE_META.idle.frames;
      const flipBlend = 1 - Math.exp(-22 * dt);
      p.flipScaleX += (p.facing - p.flipScaleX) * flipBlend;
      updateBucket(dt);
    } else if (world.state === STATES.CUTSCENE_JUMP || world.state === STATES.CUTSCENE_TUNNEL) {
      updateCutscene(dt);
    }
    updateParticles(dt);
  }

  /* ==================== Canvas 渲染 ==================== */
  function drawCourtyardBackdrop() {
    const { drawW, drawH, offsetX, offsetY } = world.cam;
    const grad = ctx.createLinearGradient(0, 0, 0, world.h);
    grad.addColorStop(0, "#a8dbf5");
    grad.addColorStop(0.24, "#d8eef9");
    grad.addColorStop(0.36, "#77c3de");
    grad.addColorStop(0.48, "#d6e5df");
    grad.addColorStop(0.68, "#e8e0cf");
    grad.addColorStop(1, "#dfd4be");
    ctx.fillStyle = grad;
    ctx.fillRect(0, 0, world.w, world.h);

    if (assets.bg.ready) {
      const alpha = 1 - Math.pow(1 - Math.min(1, world.bgFade), 2);
      ctx.save();
      ctx.globalAlpha = alpha;
      ctx.drawImage(assets.bg.img, offsetX, offsetY, drawW, drawH);
      ctx.restore();
    }

    // 远海阳光碎金闪烁
    world.seaGlints.forEach((g) => {
      const s = Math.max(0, Math.sin(world.time * g.speed + g.phase));
      if (s < 0.35) return;
      const pos = worldToScreen(g.nx, g.ny);
      const alpha = (s - 0.35) * 1.1;
      ctx.fillStyle = `rgba(255, 252, 232, ${alpha.toFixed(2)})`;
      ctx.beginPath();
      ctx.ellipse(pos.x, pos.y, g.size * 2.2, g.size * 0.65, 0, 0, Math.PI * 2);
      ctx.fill();
    });
  }

  function drawPondEffects() {
    const shouldHintPond = !world.carrying && world.waterCount < MAX_WATER && world.state === STATES.PLAYING;
    SCENE.ponds.forEach((pd) => {
      const pal = LIQUIDS[pd.liquid] || LIQUIDS.water;
      const center = worldToScreen(pd.nx, pd.ny);
      const rx = pd.waveRx * world.cam.drawW;
      const ry = pd.waveRy * world.cam.drawH;
      const wavePhase = (world.time * 0.42 + pd.phase) % 1;

      // 柔和动态池塘水波纹
      ctx.strokeStyle = `rgba(${pal.ripple}, ${(0.55 * (1 - wavePhase)).toFixed(2)})`;
      ctx.lineWidth = 1.6;
      ctx.beginPath();
      ctx.ellipse(center.x, center.y, rx * (0.3 + 0.62 * wavePhase), ry * (0.3 + 0.62 * wavePhase), 0, 0, Math.PI * 2);
      ctx.stroke();

      // 空桶待舀水时外沿呼吸高光
      if (shouldHintPond) {
        const pulse = 0.5 + 0.5 * Math.sin(world.time * 2.8 + pd.phase);
        ctx.strokeStyle = `rgba(${pal.hint}, ${(0.28 + 0.38 * pulse).toFixed(2)})`;
        ctx.lineWidth = 2.6;
        ctx.beginPath();
        ctx.ellipse(center.x, center.y, rx * (0.98 + 0.08 * pulse), ry * (0.98 + 0.08 * pulse), 0, 0, Math.PI * 2);
        ctx.stroke();
      }
    });
  }

  function drawWellStates() {
    const well = SCENE.well;
    const center = worldToScreen(well.nx, well.ny);
    const rx = well.waterRx * world.cam.drawW;
    const ry = well.waterRy * world.cam.drawH;
    const pulse = 0.5 + 0.5 * Math.sin(world.time * 3.0);
    const tint = wellTint();

    // 提满前往古井时外围呼吸提示光环
    if (world.carrying && world.waterCount < MAX_WATER && world.state === STATES.PLAYING) {
      const carryPal = LIQUIDS[world.carryLiquid] || LIQUIDS.water;
      ctx.strokeStyle = `rgba(${carryPal.hint}, ${(0.36 + 0.42 * pulse).toFixed(2)})`;
      ctx.lineWidth = 3;
      ctx.beginPath();
      ctx.ellipse(center.x, center.y + ry * 0.25, rx * (1.42 + 0.1 * pulse), ry * (1.55 + 0.1 * pulse), 0, 0, Math.PI * 2);
      ctx.stroke();
    }

    ctx.save();
    ctx.beginPath();
    ctx.ellipse(center.x, center.y, rx, ry, 0, 0, Math.PI * 2);
    ctx.clip();

    if (world.waterCount === 0) {
      // 0/2：干涸古井底（遮盖原图水光）
      const dryGrad = ctx.createRadialGradient(center.x, center.y - ry * 0.2, rx * 0.1, center.x, center.y, rx * 1.1);
      dryGrad.addColorStop(0, "#4c4842");
      dryGrad.addColorStop(0.6, "#37342f");
      dryGrad.addColorStop(1, "#272521");
      ctx.fillStyle = dryGrad;
      ctx.fillRect(center.x - rx - 4, center.y - ry - 4, rx * 2 + 8, ry * 2 + 8);

      // 干涸石底纹
      ctx.strokeStyle = "rgba(18, 16, 14, 0.42)";
      ctx.lineWidth = 1.4;
      ctx.beginPath();
      ctx.moveTo(center.x - rx * 0.45, center.y + ry * 0.1);
      ctx.lineTo(center.x - rx * 0.08, center.y + ry * 0.28);
      ctx.lineTo(center.x + rx * 0.35, center.y - ry * 0.08);
      ctx.stroke();
    } else if (world.waterCount === 1) {
      // 1/2：半液位
      const rWave = (world.time * 0.55) % 1;
      if (tint === "milk") {
        ctx.fillStyle = "rgba(246, 238, 224, 0.92)";
        ctx.fillRect(center.x - rx - 4, center.y - ry - 4, rx * 2 + 8, ry * 2 + 8);
        ctx.strokeStyle = `rgba(176, 142, 108, ${(0.55 * (1 - rWave)).toFixed(2)})`;
      } else {
        ctx.fillStyle = "rgba(28, 72, 92, 0.45)";
        ctx.fillRect(center.x - rx - 4, center.y - ry - 4, rx * 2 + 8, ry * 2 + 8);
        ctx.strokeStyle = `rgba(220, 252, 255, ${(0.55 * (1 - rWave)).toFixed(2)})`;
      }
      ctx.lineWidth = 1.6;
      ctx.beginPath();
      ctx.ellipse(center.x, center.y + ry * 0.1, rx * (0.25 + 0.65 * rWave), ry * (0.25 + 0.65 * rWave), 0, 0, Math.PI * 2);
      ctx.stroke();
    } else {
      // 2/2：满液位魔力涌动
      if (tint === "milk") {
        const milkGrad = ctx.createRadialGradient(center.x, center.y - ry * 0.18, rx * 0.08, center.x, center.y, rx * 1.12);
        milkGrad.addColorStop(0, "#fffaf0");
        milkGrad.addColorStop(1, "#f1e4cf");
        ctx.fillStyle = milkGrad;
        ctx.fillRect(center.x - rx - 4, center.y - ry - 4, rx * 2 + 8, ry * 2 + 8);
      } else if (tint === "mixed") {
        ctx.fillStyle = "rgba(206, 230, 238, 0.80)";
        ctx.fillRect(center.x - rx - 4, center.y - ry - 4, rx * 2 + 8, ry * 2 + 8);
      }
      for (let k = 0; k < 2; k += 1) {
        const wv = (world.time * 0.6 + k * 0.5) % 1;
        const ringRgb = tint === "milk" ? (k === 0 ? "176, 142, 108" : "255, 255, 255") : "255, 255, 255";
        ctx.strokeStyle = `rgba(${ringRgb}, ${(0.68 * (1 - wv)).toFixed(2)})`;
        ctx.lineWidth = 1.8;
        ctx.beginPath();
        ctx.ellipse(center.x, center.y, rx * wv, ry * wv, 0, 0, Math.PI * 2);
        ctx.stroke();
      }
    }
    ctx.restore();

    // 2/2：井外柔和光晕与升腾星尘
    if (world.waterCount >= MAX_WATER) {
      const auraRgb = tint === "milk" ? "255, 232, 196" : (tint === "mixed" ? "196, 232, 240" : "118, 240, 232");
      const aura = ctx.createRadialGradient(center.x, center.y, rx * 0.5, center.x, center.y, rx * 2.2);
      aura.addColorStop(0, `rgba(${auraRgb}, ${(0.3 + 0.12 * pulse).toFixed(2)})`);
      aura.addColorStop(1, `rgba(${auraRgb}, 0)`);
      ctx.fillStyle = aura;
      ctx.beginPath();
      ctx.ellipse(center.x, center.y, rx * 2.2, ry * 2.6, 0, 0, Math.PI * 2);
      ctx.fill();

      for (let s = 0; s < 5; s += 1) {
        const phase = (world.time * 0.55 + s * 0.2) % 1;
        const sx = center.x + Math.sin(world.time * 2 + s * 1.4) * rx * 0.72;
        const sy = center.y - phase * ry * 2.6;
        ctx.fillStyle = `rgba(255, 252, 235, ${(0.85 * (1 - phase)).toFixed(2)})`;
        ctx.beginPath();
        ctx.arc(sx, sy, 2.2 + (1 - phase) * 1.4, 0, Math.PI * 2);
        ctx.fill();
      }
    }
  }

  function drawRipples() {
    world.ripples.forEach((rp) => {
      const pos = worldToScreen(rp.nx, rp.ny);
      const rPx = rp.nr * world.cam.drawW;
      const t = rp.life / rp.maxLife;
      ctx.strokeStyle = rp.glow
        ? `rgba(46, 178, 168, ${(0.75 * (1 - t)).toFixed(2)})`
        : `rgba(255, 255, 255, ${(0.75 * (1 - t)).toFixed(2)})`;
      ctx.lineWidth = 2;
      ctx.beginPath();
      ctx.ellipse(pos.x, pos.y, rPx, rPx * 0.64, 0, 0, Math.PI * 2);
      ctx.stroke();
    });
  }

  function drawHandcraftedBucket(x, y, liquid, scale, tiltRad) {
    ctx.save();
    ctx.translate(x, y);
    if (tiltRad) ctx.rotate(tiltRad);
    ctx.scale(scale, scale);

    // 拱形提手
    ctx.strokeStyle = "#6c4b34";
    ctx.lineWidth = 2.2;
    ctx.beginPath();
    ctx.arc(0, -7, 8.2, Math.PI, 0);
    ctx.stroke();

    // 木桶主体渐变
    const woodGrad = ctx.createLinearGradient(-9, 0, 9, 0);
    woodGrad.addColorStop(0, "#b9875c");
    woodGrad.addColorStop(0.5, "#d8a87c");
    woodGrad.addColorStop(1, "#9a6c45");
    ctx.fillStyle = woodGrad;
    ctx.strokeStyle = "#4f3422";
    ctx.lineWidth = 1.8;
    ctx.beginPath();
    ctx.moveTo(-9.5, -6);
    ctx.lineTo(9.5, -6);
    ctx.lineTo(7.4, 11);
    ctx.lineTo(-7.4, 11);
    ctx.closePath();
    ctx.fill();
    ctx.stroke();

    // 木板条纹与铁箍
    ctx.strokeStyle = "rgba(79, 52, 34, 0.5)";
    ctx.lineWidth = 1.1;
    ctx.beginPath();
    ctx.moveTo(-3.2, -5.5);
    ctx.lineTo(-2.5, 10.5);
    ctx.moveTo(3.2, -5.5);
    ctx.lineTo(2.5, 10.5);
    ctx.stroke();

    ctx.strokeStyle = "#5c6c78";
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.moveTo(-8.8, 0);
    ctx.lineTo(8.8, 0);
    ctx.moveTo(-8.0, 6.5);
    ctx.lineTo(8.0, 6.5);
    ctx.stroke();

    // 桶口椭圆液面
    const pal = liquid ? (LIQUIDS[liquid] || LIQUIDS.water) : null;
    ctx.fillStyle = pal ? pal.bucket : "#563b29";
    ctx.strokeStyle = "#4f3422";
    ctx.lineWidth = 1.4;
    ctx.beginPath();
    ctx.ellipse(0, -6, 9.2, 3.1, 0, 0, Math.PI * 2);
    ctx.fill();
    ctx.stroke();

    if (pal) {
      ctx.fillStyle = pal.bucketHi;
      ctx.beginPath();
      ctx.ellipse(-2, -6.2, 4.2, 1.2, 0, 0, Math.PI * 2);
      ctx.fill();
    }
    ctx.restore();
  }

  function drawPourStream(bucketX, bucketY) {
    const wellPos = worldToScreen(SCENE.well.nx, SCENE.well.ny);
    const anim = world.player.pourAnim;
    if (!anim) return;
    const p = Math.min(1, anim.elapsed / anim.duration);
    if (p < 0.12 || p > 0.92) return;

    const pal = LIQUIDS[anim.liquid || "water"] || LIQUIDS.water;
    ctx.save();
    ctx.strokeStyle = pal.stream;
    ctx.lineWidth = 6 * Math.sin(((p - 0.12) / 0.8) * Math.PI);
    ctx.lineCap = "round";
    ctx.beginPath();
    ctx.moveTo(bucketX, bucketY - 2);
    ctx.quadraticCurveTo((bucketX + wellPos.x) * 0.5, Math.min(bucketY, wellPos.y) - 18, wellPos.x, wellPos.y);
    ctx.stroke();

    ctx.strokeStyle = pal.streamHi;
    ctx.lineWidth = 2.2;
    ctx.stroke();
    ctx.restore();
  }

  function drawCompanionBucket() {
    const p = world.player;
    if (world.state !== STATES.PLAYING || (world.waterCount >= MAX_WATER && !p.pourAnim)) return;

    const b = world.bucket;
    const bScreen = worldToScreen(b.nx, b.ny);
    const baseScale = Math.max(0.76, Math.min(1.18, world.cam.drawH / 860));
    const bucketY = bScreen.y - (20 + b.liftPx) * baseScale;
    const pulse = 0.5 + 0.5 * Math.sin(world.time * 4.2);
    const activeLiquid = p.pourAnim ? p.pourAnim.liquid : (world.carrying ? world.carryLiquid : null);
    const pal = LIQUIDS[activeLiquid || "water"] || LIQUIDS.water;

    // 独立石板地影与悬浮水灵波纹光环（防与人物发梢/裙摆穿模）
    ctx.save();
    ctx.fillStyle = "rgba(38, 52, 68, 0.20)";
    ctx.beginPath();
    ctx.ellipse(bScreen.x, bScreen.y + 4 * baseScale, 12.5 * baseScale, 4.4 * baseScale, 0, 0, Math.PI * 2);
    ctx.fill();

    ctx.strokeStyle = activeLiquid
      ? `rgba(${pal.particle}, ${(0.48 + 0.24 * pulse).toFixed(2)})`
      : `rgba(${LIQUIDS.water.particle}, ${(0.24 + 0.14 * pulse).toFixed(2)})`;
    ctx.lineWidth = (activeLiquid ? 1.8 : 1.3) * baseScale;
    ctx.beginPath();
    ctx.ellipse(bScreen.x, bucketY + 13.5 * baseScale, (11 + pulse * 1.4) * baseScale, 3.6 * baseScale, 0, 0, Math.PI * 2);
    ctx.stroke();

    if (activeLiquid) {
      for (let i = 0; i < 2; i += 1) {
        const ang = world.time * 3.4 + i * Math.PI;
        const sx = bScreen.x + Math.cos(ang) * 14 * baseScale;
        const sy = bucketY + 8 * baseScale + Math.sin(ang) * 4 * baseScale;
        ctx.fillStyle = pal.bucketHi;
        ctx.beginPath();
        ctx.arc(sx, sy, 1.9 * baseScale, 0, Math.PI * 2);
        ctx.fill();
      }
    }
    ctx.restore();

    drawHandcraftedBucket(bScreen.x, bucketY, activeLiquid, baseScale * 0.96, b.tilt);
    if (p.pourAnim) {
      drawPourStream(bScreen.x, bucketY);
    }
  }

  function drawFallbackWhale(scale) {
    const w = 68 * scale;
    const h = 84 * scale;
    ctx.save();
    ctx.fillStyle = "#3c7bb4";
    ctx.strokeStyle = "#ffffff";
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.ellipse(0, -h * 0.45, w * 0.45, h * 0.38, 0, 0, Math.PI * 2);
    ctx.fill();
    ctx.stroke();
    ctx.restore();
  }

  function drawPlayer(overrideX, overrideY, overrideScale, overrideRot, hideBucket) {
    const p = world.player;
    const screen = worldToScreen(p.nx, p.ny);
    const x = overrideX !== undefined ? overrideX : screen.x;
    const y = overrideY !== undefined ? overrideY : screen.y;
    const baseScale = Math.max(0.76, Math.min(1.18, world.cam.drawH / 860));
    const scale = (overrideScale !== undefined ? overrideScale : 1) * baseScale;

    // 选择当前渲染源：优先透明 WebP 精灵表（真实迈腿/待机呼吸/暗道潜泳），未就绪时自动降级 PNG
    let spriteEntry = null;
    let spriteMeta = null;
    let spriteFrameIdx = 0;
    if (world.state === STATES.CUTSCENE_TUNNEL) {
      if (assets.spriteFloat.ready) {
        spriteEntry = assets.spriteFloat;
        spriteMeta = SPRITE_META.float;
        spriteFrameIdx = Math.floor(world.cutsceneElapsed * spriteMeta.fps) % spriteMeta.frames;
      } else {
        loadAsset("spriteFloat");
      }
    } else if (world.state === STATES.CUTSCENE_JUMP && (assets.spriteFloat.ready || assets.spriteRun.ready)) {
      if (assets.spriteFloat.ready) {
        spriteEntry = assets.spriteFloat;
        spriteMeta = SPRITE_META.float;
        spriteFrameIdx = Math.floor(world.cutsceneElapsed * spriteMeta.fps) % spriteMeta.frames;
      } else {
        spriteEntry = assets.spriteRun;
        spriteMeta = SPRITE_META.run;
        spriteFrameIdx = Math.floor(world.cutsceneElapsed * spriteMeta.maxFps) % spriteMeta.frames;
      }
    } else if (p.pourAnim) {
      if (p.pourAnim.fromBelow && assets.back.ready) {
        // 站在古井下侧倒水：背对镜头面向井口，渲染 mascot_back.png
        spriteEntry = null;
      } else if (assets.spriteIdle.ready) {
        // 站在古井上侧/北侧倒水（或 P1 背面图尚未就绪）：正面朝下看向井口与镜头
        spriteEntry = assets.spriteIdle;
        spriteMeta = SPRITE_META.idle;
        spriteFrameIdx = Math.floor(p.animFrame) % spriteMeta.frames;
      }
    } else if (world.state !== STATES.CUTSCENE_JUMP) {
      if (p.moving && assets.spriteRun.ready) {
        spriteEntry = assets.spriteRun;
        spriteMeta = SPRITE_META.run;
        spriteFrameIdx = Math.floor(p.animFrame) % spriteMeta.frames;
      } else if (!p.moving && assets.spriteIdle.ready) {
        spriteEntry = assets.spriteIdle;
        spriteMeta = SPRITE_META.idle;
        spriteFrameIdx = Math.floor(p.animFrame) % spriteMeta.frames;
      }
    }

    const usingSprite = Boolean(spriteEntry && spriteMeta);
    // 使用精灵表时自身已含真实步态与呼吸起伏，大幅降低程序化弹跳避免双倍晃动
    const bob = usingSprite
      ? (p.moving ? Math.abs(Math.sin(p.walkPhase)) * 1.6 * p.speedRatio * baseScale : 0)
      : (p.moving ? Math.abs(Math.sin(p.walkPhase)) * 7 * baseScale : Math.sin(world.time * 2.8) * 2 * baseScale);
    const walkTilt = usingSprite
      ? (p.moving ? Math.sin(p.walkPhase) * 0.022 * p.speedRatio : 0)
      : (p.moving ? Math.sin(p.walkPhase) * 0.05 : 0);
    const dizzyShake = p.dizzyTimer > 0 ? Math.sin(world.time * 26) * 4 : 0;
    const pourLean = p.pourAnim ? p.pourAnim.wellDir * 0.07 * Math.sin((p.pourAnim.elapsed / p.pourAnim.duration) * Math.PI) : 0;

    let sqX = 1;
    let sqY = 1;
    if (p.squish > 0) {
      const u = 1 - p.squish;
      sqY = 1 - 0.16 * Math.exp(-5 * u) * Math.sin(u * Math.PI * 2.4);
      sqX = 1 / sqY;
    }

    if (overrideScale === undefined) {
      const shadowPulse = p.moving ? 1 - Math.abs(Math.sin(p.walkPhase)) * 0.08 * p.speedRatio : 1;
      ctx.fillStyle = "rgba(38, 52, 68, 0.28)";
      ctx.beginPath();
      ctx.ellipse(x, y + 4 * baseScale, 25 * baseScale * shadowPulse, 8.5 * baseScale * shadowPulse, 0, 0, Math.PI * 2);
      ctx.fill();
    }

    ctx.save();
    ctx.translate(x + dizzyShake, y - bob);
    if (overrideRot) ctx.rotate(overrideRot);
    else ctx.rotate(walkTilt + pourLean);
    ctx.scale(scale * sqX, scale * sqY);

    const drawHeight = usingSprite ? 112 : 108;

    if (usingSprite) {
      const drawWidth = drawHeight * (spriteMeta.frameW / spriteMeta.frameH);
      const sx = spriteFrameIdx * spriteMeta.frameW;
      const nativeFacing = spriteMeta.nativeFacing || -1;
      const rawFlip = world.state === STATES.CUTSCENE_TUNNEL ? 1 : p.flipScaleX * nativeFacing;
      const safeFlip = Math.abs(rawFlip) < 0.15 ? (rawFlip >= 0 ? 0.15 : -0.15) : rawFlip;
      ctx.save();
      ctx.scale(safeFlip, 1);
      ctx.drawImage(
        spriteEntry.img,
        sx,
        0,
        spriteMeta.frameW,
        spriteMeta.frameH,
        -drawWidth * 0.5,
        -drawHeight,
        drawWidth,
        drawHeight
      );
      ctx.restore();
    } else {
      const poseKey = p.pose in assets ? p.pose : "front";
      const entry = assets[poseKey];
      const p0Failed = assets.spriteIdle.failed || assets.spriteRun.failed;
      const needCutsceneFallback = world.state === STATES.CUTSCENE_TUNNEL && assets.spriteFloat.failed;
      if (!entry.ready && (p0Failed || needCutsceneFallback)) {
        loadAsset(poseKey);
      }
      if (entry.ready) {
        const aspect = entry.img.naturalWidth / Math.max(1, entry.img.naturalHeight);
        const drawWidth = drawHeight * aspect;
        ctx.save();
        // mascot_side.png 原图朝左：向左走不翻转，向右走水平翻转
        if (poseKey === "side" && p.facing > 0) {
          ctx.scale(-1, 1);
        }
        ctx.drawImage(entry.img, -drawWidth * 0.5, -drawHeight, drawWidth, drawHeight);
        ctx.restore();
      } else {
        drawFallbackWhale(1);
      }
    }

    // 晕眩腮红与头顶绕圈金色小星星
    if (p.dizzyTimer > 0) {
      ctx.fillStyle = "rgba(235, 108, 134, 0.45)";
      ctx.beginPath();
      ctx.ellipse(-18, -56, 6, 3.5, 0, 0, Math.PI * 2);
      ctx.ellipse(18, -56, 6, 3.5, 0, 0, Math.PI * 2);
      ctx.fill();

      for (let i = 0; i < 3; i += 1) {
        const a = world.time * 6.5 + (i * Math.PI * 2) / 3;
        const sx = Math.cos(a) * 26;
        const sy = -drawHeight - 8 + Math.sin(a) * 6;
        ctx.fillStyle = "#f2b84b";
        ctx.strokeStyle = "#946416";
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.arc(sx, sy, 3.8, 0, Math.PI * 2);
        ctx.fill();
        ctx.stroke();
      }
    }

    ctx.restore();
  }

  function drawPetalsAndParticles() {
    // 飘浮微光花瓣
    world.petals.forEach((pt) => {
      const px = pt.nx * world.w;
      const py = pt.ny * world.h;
      ctx.fillStyle = pt.pink ? "rgba(244, 174, 198, 0.72)" : "rgba(255, 250, 224, 0.75)";
      ctx.beginPath();
      ctx.ellipse(px, py, pt.r, pt.r * 0.65, world.time + pt.phase, 0, Math.PI * 2);
      ctx.fill();
    });

    // 交互水花粒子
    world.particles.forEach((pt) => {
      const pos = worldToScreen(pt.nx, pt.ny);
      const alpha = 1 - pt.life / pt.maxLife;
      if (pt.tone === "glow") {
        ctx.fillStyle = `rgba(56, 196, 198, ${(alpha * 0.9).toFixed(2)})`;
      } else if (pt.tone === "milk") {
        ctx.fillStyle = `rgba(${LIQUIDS.milk.particle}, ${(alpha * 0.94).toFixed(2)})`;
      } else if (pt.tone === "mist") {
        ctx.fillStyle = `rgba(196, 182, 158, ${(alpha * 0.72).toFixed(2)})`;
      } else {
        ctx.fillStyle = `rgba(116, 214, 232, ${(alpha * 0.92).toFixed(2)})`;
      }
      ctx.beginPath();
      ctx.arc(pos.x, pos.y, pt.r, 0, Math.PI * 2);
      ctx.fill();
      if (pt.tone === "milk") {
        ctx.strokeStyle = `rgba(196, 166, 130, ${(alpha * 0.55).toFixed(2)})`;
        ctx.lineWidth = 0.8;
        ctx.stroke();
      }
    });
  }

  function drawMobileEdgeGuides() {
    if (world.state !== STATES.PLAYING || world.w >= 760 || world.cam.drawW <= world.w + 8) return;
    if (world.waterCount >= MAX_WATER || world.carrying) return;

    const showLeft = world.cam.offsetX < -24;
    const showRight = world.cam.offsetX > world.w - world.cam.drawW + 24;
    const yMid = world.h * 0.70;

    ctx.save();
    ctx.font = '700 12px "Segoe UI", "PingFang SC", sans-serif';
    ctx.textBaseline = "middle";

    if (showLeft) {
      ctx.fillStyle = "rgba(251, 248, 243, 0.88)";
      ctx.strokeStyle = "rgba(46, 111, 179, 0.35)";
      ctx.lineWidth = 1.2;
      ctx.beginPath();
      ctx.roundRect(10, yMid - 17, 74, 34, 17);
      ctx.fill();
      ctx.stroke();
      ctx.fillStyle = "#225a96";
      ctx.textAlign = "center";
      ctx.fillText("◀ 泉池", 47, yMid + 0.5);
    }

    if (showRight) {
      ctx.fillStyle = "rgba(251, 248, 243, 0.88)";
      ctx.strokeStyle = "rgba(46, 111, 179, 0.35)";
      ctx.lineWidth = 1.2;
      ctx.beginPath();
      ctx.roundRect(world.w - 84, yMid - 17, 74, 34, 17);
      ctx.fill();
      ctx.stroke();
      ctx.fillStyle = "#225a96";
      ctx.textAlign = "center";
      ctx.fillText("泉池 ▶", world.w - 47, yMid + 0.5);
    }
    ctx.restore();
  }

  function drawSpeechBubble() {
    if (world.bubble.timer <= 0 || !world.bubble.text) return;
    if (world.state === STATES.CUTSCENE_JUMP || world.state === STATES.CUTSCENE_TUNNEL) return;

    const pScreen = worldToScreen(world.player.nx, world.player.ny);
    const text = world.bubble.text;

    ctx.save();
    ctx.font = '600 12.5px "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif';
    const textW = ctx.measureText(text).width;
    const padX = 14;
    const boxW = Math.min(world.w - 24, textW + padX * 2);
    const boxH = 35;

    const boxX = Math.max(12, Math.min(world.w - boxW - 12, pScreen.x - boxW * 0.5));
    const boxY = Math.max(72, pScreen.y - 146);

    const alpha = world.bubble.timer < 0.4 ? world.bubble.timer / 0.4 : 1;
    ctx.globalAlpha = alpha;

    ctx.shadowColor = "rgba(27, 50, 75, 0.16)";
    ctx.shadowBlur = 14;
    ctx.shadowOffsetY = 5;

    ctx.fillStyle = "rgba(255, 253, 249, 0.94)";
    ctx.strokeStyle = "rgba(46, 111, 179, 0.36)";
    ctx.lineWidth = 1.4;
    ctx.beginPath();
    ctx.roundRect(boxX, boxY, boxW, boxH, 13);
    ctx.fill();
    ctx.shadowColor = "transparent";
    ctx.stroke();

    const tipX = Math.max(boxX + 16, Math.min(boxX + boxW - 16, pScreen.x));
    ctx.fillStyle = "rgba(255, 253, 249, 0.94)";
    ctx.beginPath();
    ctx.moveTo(tipX - 6, boxY + boxH - 1);
    ctx.lineTo(tipX, boxY + boxH + 7);
    ctx.lineTo(tipX + 6, boxY + boxH - 1);
    ctx.closePath();
    ctx.fill();

    ctx.fillStyle = "#1b324b";
    ctx.textBaseline = "middle";
    ctx.textAlign = "center";
    ctx.fillText(text, boxX + boxW * 0.5, boxY + boxH * 0.5 + 0.5, boxW - 18);

    ctx.restore();
  }

  function drawCutsceneJump() {
    const t = Math.min(1, world.cutsceneElapsed / JUMP_DURATION);
    const wellScreen = worldToScreen(SCENE.well.nx, SCENE.well.ny);
    const zoom = 1 + 0.28 * Math.min(1, t * 1.4);

    ctx.save();
    ctx.translate(wellScreen.x, wellScreen.y);
    ctx.scale(zoom, zoom);
    ctx.translate(-wellScreen.x, -wellScreen.y);

    drawCourtyardBackdrop();
    drawPondEffects();
    drawWellStates();
    drawRipples();

    const startScreen = worldToScreen(world.jumpStartNx, world.jumpStartNy);
    if (t < 0.18) {
      const p = t / 0.18;
      world.player.pose = "front";
      ctx.save();
      ctx.translate(startScreen.x, startScreen.y);
      ctx.scale(1 + 0.14 * p, 1 - 0.16 * p);
      drawPlayer(0, 0, 1, 0, true);
      ctx.restore();
    } else {
      const u = (t - 0.18) / 0.82;
      const easeU = 1 - Math.pow(1 - u, 1.5);
      const x = startScreen.x + (wellScreen.x - startScreen.x) * easeU;
      const baseY = startScreen.y + (wellScreen.y - startScreen.y) * easeU;
      const arc = Math.sin(u * Math.PI) * 130;
      const sc = 1 - 0.45 * u;
      const rot = u * 0.5 * (wellScreen.x >= startScreen.x ? 1 : -1);
      world.player.pose = u > 0.4 ? "back" : "front";
      drawPlayer(x, baseY - arc, sc, rot, true);
    }

    drawPetalsAndParticles();
    ctx.restore();
  }

  function drawCutsceneTunnel() {
    const { w, h, cutsceneElapsed } = world;
    const progress = Math.min(1, cutsceneElapsed / TUNNEL_DURATION);
    const cx = w * 0.5;
    const cy = h * 0.46;
    const maxRadius = Math.hypot(w, h) * 0.7;
    const theme = TUNNEL_THEMES[world.route] || TUNNEL_THEMES.water;

    // 秘密暗道辐射渐变（清水海蓝 / 牛奶奶白）
    const seaGrad = ctx.createRadialGradient(cx, cy, 12, cx, cy, maxRadius);
    seaGrad.addColorStop(0, theme.stops[0]);
    seaGrad.addColorStop(0.24, theme.stops[1]);
    seaGrad.addColorStop(0.58, theme.stops[2]);
    seaGrad.addColorStop(1, theme.stops[3]);
    ctx.fillStyle = seaGrad;
    ctx.fillRect(0, 0, w, h);

    // 上方阳光丁达尔折射光束
    ctx.save();
    for (let i = -2; i <= 2; i += 1) {
      const rayGrad = ctx.createLinearGradient(cx + i * 90, 0, cx + i * 35, h);
      rayGrad.addColorStop(0, "rgba(255, 252, 232, 0.24)");
      rayGrad.addColorStop(1, "rgba(255, 252, 232, 0)");
      ctx.fillStyle = rayGrad;
      ctx.beginPath();
      ctx.moveTo(cx + i * 95 - 32, 0);
      ctx.lineTo(cx + i * 95 + 32, 0);
      ctx.lineTo(cx + i * 30 + 85, h);
      ctx.lineTo(cx + i * 30 - 85, h);
      ctx.closePath();
      ctx.fill();
    }
    ctx.restore();

    // 透视石拱环高速飞掠
    const sortedArches = [...world.tunnelArches].sort((a, b) => b.z - a.z);
    sortedArches.forEach((arch) => {
      const perspective = 1 / Math.max(0.09, arch.z * 3.5);
      const rad = Math.min(maxRadius * 1.2, 30 * perspective);
      const alpha = Math.min(0.7, (1 - arch.z) * 0.78);
      ctx.strokeStyle = `rgba(${theme.arch}, ${(alpha * 0.68).toFixed(2)})`;
      ctx.lineWidth = Math.max(2, 6.5 * (1 - arch.z));
      ctx.beginPath();
      ctx.ellipse(cx, cy, rad * 1.12, rad * 0.92, 0, 0, Math.PI * 2);
      ctx.stroke();
    });

    // 清透气泡高速上浮
    world.tunnelBubbles.forEach((b) => {
      const perspective = 1 / Math.max(0.1, b.z * 3.2);
      const radial = b.dist * 62 * perspective;
      const bx = cx + Math.cos(b.angle) * radial;
      const by = cy + Math.sin(b.angle) * radial;
      const br = b.r * Math.min(2.2, 0.45 * perspective);
      ctx.fillStyle = theme.bubbleFill;
      ctx.strokeStyle = theme.bubbleStroke;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.arc(bx, by, br, 0, Math.PI * 2);
      ctx.fill();
      ctx.stroke();
    });

    // 尽头工坊舱门光晕逐渐铺满全屏
    const portalR = 28 + Math.pow(progress, 2.0) * maxRadius * 1.08;
    const portalGrad = ctx.createRadialGradient(cx, cy, 4, cx, cy, portalR);
    portalGrad.addColorStop(0, "rgba(255, 253, 246, 0.96)");
    portalGrad.addColorStop(0.5, theme.portalMid);
    portalGrad.addColorStop(1, "rgba(46, 111, 179, 0)");
    ctx.fillStyle = portalGrad;
    ctx.beginPath();
    ctx.arc(cx, cy, portalR, 0, Math.PI * 2);
    ctx.fill();

    // 大肥鱼背影摆尾顺流潜向舱门
    const fishScale = Math.max(0.32, 0.96 - progress * 0.56);
    const fishY = cy + 72 - progress * 48;
    const sway = Math.sin(cutsceneElapsed * 14) * 7;
    world.player.pose = "back";
    drawPlayer(cx + sway, fishY, fishScale, sway * 0.012, true);

    if (progress > 0.72) {
      const fade = (progress - 0.72) / 0.28;
      ctx.fillStyle = `rgba(${theme.fadeRgb}, ${(fade * 0.95).toFixed(2)})`;
      ctx.fillRect(0, 0, w, h);
    }
  }

  function render() {
    ctx.save();
    ctx.scale(world.dpr, world.dpr);

    if (world.state === STATES.CUTSCENE_JUMP) {
      drawCutsceneJump();
    } else if (world.state === STATES.CUTSCENE_TUNNEL) {
      drawCutsceneTunnel();
    } else {
      drawCourtyardBackdrop();
      drawPondEffects();
      drawWellStates();
      drawRipples();
      if (world.bucket.ny < world.player.ny) {
        drawCompanionBucket();
        drawPlayer();
      } else {
        drawPlayer();
        drawCompanionBucket();
      }
      drawPetalsAndParticles();
      drawMobileEdgeGuides();
      drawSpeechBubble();
    }

    ctx.restore();
  }

  /* ==================== 事件绑定与主循环 ==================== */
  function bindEvents() {
    window.addEventListener("resize", resizeStage);
    canvas.addEventListener("pointerdown", handleCanvasPointerDown);

    if (quickLoginBtn) {
      quickLoginBtn.addEventListener("click", () => {
        portalSound.unlock();
        openAuthModal();
      });
    }
    if (modalCloseBtn) modalCloseBtn.addEventListener("click", closeAuthModal);
    if (authModal) {
      authModal.addEventListener("click", (ev) => {
        if (ev.target === authModal) closeAuthModal();
      });
    }
    if (actionBtn) {
      actionBtn.addEventListener("click", () => {
        portalSound.unlock();
        const act = actionBtn.dataset.action || "";
        if (act === "open-modal") openAuthModal();
        else if (act === "pour") beginPourSequence();
        else if (act === "scoop") {
          const pondInfo = nearestPondInfo();
          if (pondInfo) executeScoop(pondInfo.pond);
        } else if (act === "goto-well") {
          navigateToWell();
        } else if (act === "goto-pond-left") {
          navigateToPond(0);
        } else if (act === "goto-pond-right") {
          navigateToPond(1);
        }
      });
    }
    if (cutsceneSkip) cutsceneSkip.addEventListener("click", finishRedirect);
    if (loginForm) loginForm.addEventListener("submit", handleFormSubmit);

    // 更新记录弹窗（独立轻弹窗，严格纯 DOM 构造零 HTML 注入，不干扰鉴权与游戏状态）
    const clOpenBtn = document.getElementById("changelog-open-btn");
    const clModal = document.getElementById("changelog-modal");
    const clCloseBtn = document.getElementById("changelog-close-btn");
    const clList = document.getElementById("login-changelog-list");
    let clLoaded = false;

    const isChangelogOpen = () => Boolean(clModal && !clModal.hidden);

    async function loadLoginChangelog() {
      if (!clList || clLoaded) return;
      try {
        const resp = await fetch(`/_login/assets/changelog.json${assetVersionQuery}`);
        if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
        const data = await resp.json();
        const releases = Array.isArray(data && data.releases) ? data.releases : [];
        clList.textContent = "";
        if (!releases.length) {
          const empty = document.createElement("p");
          empty.className = "changelog-loading";
          empty.textContent = "暂无更新记录";
          clList.appendChild(empty);
          return;
        }
        releases.forEach((rel, idx) => {
          const card = document.createElement("article");
          card.className = idx === 0 ? "changelog-entry is-latest" : "changelog-entry";

          const head = document.createElement("div");
          head.className = "changelog-entry-head";

          const meta = document.createElement("div");
          meta.className = "changelog-entry-meta";

          const ver = document.createElement("span");
          ver.className = "changelog-entry-ver";
          ver.textContent = `v${String(rel.version || "")}`;
          meta.appendChild(ver);

          if (rel.tag) {
            const tag = document.createElement("span");
            tag.className = "changelog-entry-tag";
            tag.textContent = String(rel.tag);
            meta.appendChild(tag);
          }

          const title = document.createElement("strong");
          title.className = "changelog-entry-title";
          title.textContent = String(rel.title || "");
          meta.appendChild(title);

          const dateEl = document.createElement("time");
          dateEl.className = "changelog-entry-date";
          dateEl.textContent = String(rel.date || "");

          head.appendChild(meta);
          head.appendChild(dateEl);
          card.appendChild(head);

          const highlights = Array.isArray(rel.highlights) ? rel.highlights : [];
          if (highlights.length) {
            const ul = document.createElement("ul");
            highlights.forEach((line) => {
              const li = document.createElement("li");
              li.textContent = String(line || "");
              ul.appendChild(li);
            });
            card.appendChild(ul);
          }
          clList.appendChild(card);
        });
        clLoaded = true;
      } catch (err) {
        clList.textContent = "";
        const fail = document.createElement("p");
        fail.className = "changelog-loading";
        fail.textContent = `更新记录加载失败：${err && err.message ? err.message : "请稍后重试"}`;
        clList.appendChild(fail);
      }
    }

    function openChangelogModal() {
      if (!clModal) return;
      clModal.hidden = false;
      world.keys.clear();
      loadLoginChangelog();
      if (clCloseBtn) clCloseBtn.focus();
    }

    function closeChangelogModal() {
      if (!clModal || clModal.hidden) return;
      clModal.hidden = true;
      if (clOpenBtn) clOpenBtn.focus();
    }

    if (clOpenBtn) clOpenBtn.addEventListener("click", openChangelogModal);
    if (clCloseBtn) clCloseBtn.addEventListener("click", closeChangelogModal);
    if (clModal) {
      clModal.addEventListener("click", (ev) => {
        if (ev.target === clModal) closeChangelogModal();
      });
    }

    window.addEventListener("keydown", (ev) => {
      if (isChangelogOpen()) {
        if (ev.code === "Escape") {
          ev.preventDefault();
          closeChangelogModal();
        }
        return;
      }
      portalSound.unlock();
      if (world.state === STATES.CUTSCENE_JUMP || world.state === STATES.CUTSCENE_TUNNEL) {
        if (ev.code === "Space" || ev.code === "Enter" || ev.code === "Escape") {
          ev.preventDefault();
          finishRedirect();
        }
        return;
      }

      if (world.state === STATES.AUTH_MODAL) {
        if (ev.code === "Escape") {
          ev.preventDefault();
          closeAuthModal();
        }
        return;
      }

      if (world.state === STATES.PLAYING) {
        if (["KeyW", "KeyA", "KeyS", "KeyD", "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight"].includes(ev.code)) {
          ev.preventDefault();
          world.keys.add(ev.code);
        } else if (ev.code === "Space" || ev.code === "KeyE") {
          ev.preventDefault();
          triggerContextInteraction();
        }
      }
    });

    window.addEventListener("keyup", (ev) => {
      world.keys.delete(ev.code);
    });
  }

  let lastFrame = performance.now();
  function loop(now) {
    const dt = Math.min(0.05, Math.max(0.001, (now - lastFrame) / 1000));
    lastFrame = now;
    step(dt);
    render();
    window.requestAnimationFrame(loop);
  }

  function bootstrap() {
    initAmbientDecor();
    preloadAssets();
    resizeStage();
    bindEvents();

    if (loginFeedback && !loginFeedback.hidden && loginFeedback.textContent.trim()) {
      setState(STATES.AUTH_MODAL);
    } else {
      setState(STATES.PLAYING);
    }

    window.requestAnimationFrame(loop);
  }

  bootstrap();
})();
