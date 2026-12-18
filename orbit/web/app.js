/* Orbit — interface locale. Aucune dépendance, aucun appel réseau externe. */
(() => {
  "use strict";

  // ------------------------------------------------------------------ setup
  const TOKEN_KEY = "orbit_token";
  const params = new URLSearchParams(location.search);
  let token = params.get("t") || localStorage.getItem(TOKEN_KEY) || "";
  if (params.get("t")) {
    localStorage.setItem(TOKEN_KEY, params.get("t"));
    history.replaceState({}, "", location.pathname);
  }
  const headers = () => ({ "Content-Type": "application/json", "X-Orbit-Token": token });

  const $ = (id) => document.getElementById(id);
  const esc = (value) =>
    String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  const state = {
    device: {},
    peers: [],
    transfers: new Map(),
    activities: [],
    settings: {},
    capabilities: {},
    screen: {},
    android: {},
  };
  let pairingPeer = null;

  // ------------------------------------------------------------------ icons
  const ICONS = {
    macos: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"><rect x="3" y="4.5" width="18" height="12" rx="2"/><path d="M1.5 19.5h21"/></svg>',
    windows: '<svg viewBox="0 0 24 24" fill="currentColor"><rect x="3" y="3" width="8" height="8" rx="1.2"/><rect x="13" y="3" width="8" height="8" rx="1.2"/><rect x="3" y="13" width="8" height="8" rx="1.2"/><rect x="13" y="13" width="8" height="8" rx="1.2"/></svg>',
    linux: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><rect x="2.5" y="4" width="19" height="16" rx="2.5"/><path d="M6.5 9.5 9.5 12l-3 2.5M12 15h5"/></svg>',
    android: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"><path d="M5 11.5a7 7 0 0 1 14 0v5.5a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2z"/><path d="M8 5 6.5 3M16 5l1.5-2M9 9.5h.01M15 9.5h.01"/></svg>',
    ios: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"><rect x="6" y="2.5" width="12" height="19" rx="3"/><path d="M10.5 5h3"/></svg>',
    web: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"><circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3c2.6 3 2.6 15 0 18M12 3c-2.6 3-2.6 15 0 18"/></svg>',
    unknown: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5"><rect x="4" y="4" width="16" height="16" rx="3"/></svg>',
    send: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M12 19V5M6 11l6-6 6 6"/></svg>',
    bell: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"><path d="M6 9a6 6 0 1 1 12 0c0 4 1.5 5.5 1.5 5.5h-15S6 13 6 9"/><path d="M10 18.5a2 2 0 0 0 4 0"/></svg>',
    trash: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"><path d="M4 7h16M9.5 7V5h5v2M6.5 7l.8 12.5h9.4L17.5 7"/></svg>',
  };

  const platformLabel = (p) =>
    ({ macos: "macOS", windows: "Windows", linux: "Linux", android: "Android", ios: "iOS", web: "Navigateur" }[p] || "Appareil");

  const humanSize = (bytes) => {
    const units = ["o", "Ko", "Mo", "Go", "To"];
    let value = Number(bytes) || 0;
    let index = 0;
    while (value >= 1024 && index < units.length - 1) {
      value /= 1024;
      index += 1;
    }
    return `${index === 0 ? Math.round(value) : value.toFixed(1)} ${units[index]}`;
  };

  const timeAgo = (ts) => {
    if (!ts) return "";
    const diff = Date.now() / 1000 - ts;
    if (diff < 10) return "à l'instant";
    if (diff < 60) return `il y a ${Math.floor(diff)} s`;
    if (diff < 3600) return `il y a ${Math.floor(diff / 60)} min`;
    if (diff < 86400) return `il y a ${Math.floor(diff / 3600)} h`;
    return `il y a ${Math.floor(diff / 86400)} j`;
  };

  const clock = (ts) =>
    new Date(ts * 1000).toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit" });

  // ------------------------------------------------------------------ toasts
  function toast(message, kind = "") {
    const node = document.createElement("div");
    node.className = `toast ${kind}`.trim();
    node.textContent = message;
    $("toasts").appendChild(node);
    setTimeout(() => {
      node.style.opacity = "0";
      node.style.transform = "translateY(6px)";
      node.style.transition = "all .25s ease";
      setTimeout(() => node.remove(), 260);
    }, 3200);
  }

  // ------------------------------------------------------------------ API
  async function api(action, extra = {}) {
    try {
      const response = await fetch("/api/action", {
        method: "POST",
        headers: headers(),
        body: JSON.stringify({ action, ...extra }),
      });
      if (response.status === 401) {
        toast("Jeton invalide : relance `orbit start`", "error");
        return { ok: false, error: "unauthorized" };
      }
      return await response.json();
    } catch (error) {
      toast("Orbit injoignable", "error");
      return { ok: false, error: String(error) };
    }
  }

  // ------------------------------------------------------------------ rendu
  function applyState(next) {
    state.device = next.device || {};
    state.peers = next.peers || [];
    state.activities = next.activities || [];
    state.settings = next.settings || {};
    state.capabilities = next.capabilities || {};
    state.transfers = new Map((next.transfers || []).map((t) => [t.id, t]));
    state.screen = next.screen || {};
    state.android = next.android || {};
    renderAll();
  }

  function renderAll() {
    renderSelf();
    renderPeers();
    renderTransfers();
    renderActivities();
    renderTargets();
    renderSettingsInputs();
    renderScreen();
    renderAndroid();
  }

  function renderSelf() {
    const device = state.device;
    const battery = (device.status || {}).battery;
    $("self-name").textContent = device.name || "Cet appareil";
    $("self-os").textContent = `${device.os || platformLabel(device.platform)} · Orbit ${device.version || ""}`.trim();
    $("self-ip").textContent = device.address || "—";
    $("self-battery").textContent = battery ? `${battery.percent}%${battery.charging ? " · en charge" : ""}` : "secteur";
    $("self-dir").textContent = device.receive_dir || "—";
    $("self-dir").title = device.receive_dir || "";
    $("self-fingerprint").textContent = device.fingerprint || "—";
    $("self-label").textContent = device.name || "Cet appareil";
    $("self-dot").className = "dot on";

    const connected = state.peers.filter((p) => p.status === "connected").length;
    $("peer-count").textContent =
      connected === 0 ? "Aucun appareil connecté" : `${connected} connecté${connected > 1 ? "s" : ""}`;
  }

  function batteryMarkup(battery) {
    if (!battery || typeof battery.percent !== "number") return "";
    const level = battery.percent;
    const cls = level < 20 ? "low" : level < 45 ? "mid" : "";
    return `<div class="battery"><div class="battery-bar"><div class="battery-fill ${cls}" style="width:${Math.max(3, level)}%"></div></div><span>${level}%</span></div>`;
  }

  function renderPeers() {
    const container = $("peers");
    if (!state.peers.length) {
      container.innerHTML = `<p class="empty">Aucun appareil détecté. Ouvre Orbit sur un autre appareil du même Wi-Fi, ou connecte-le par son adresse.</p>`;
      return;
    }
    container.innerHTML = state.peers
      .map((peer) => {
        const status = peer.status;
        const label =
          { connected: "connecté", available: "détecté", pairing: "appairage…", connecting: "connexion…", unpaired: "non autorisé" }[status] ||
          (peer.trusted ? "hors ligne" : "non appairé");
        const icon = ICONS[peer.platform] || ICONS.unknown;
        return `<div class="peer ${status === "connected" ? "connected" : ""}" data-peer="${esc(peer.id)}">
          <div class="tile ${esc(peer.platform)}">${icon}</div>
          <div class="peer-main">
            <div class="peer-name">${esc(peer.name)}</div>
            <div class="peer-sub"><span class="status-dot ${esc(status)}"></span>${esc(label)} · ${esc(platformLabel(peer.platform))}</div>
          </div>
          <div class="peer-actions">
            ${batteryMarkup(peer.battery)}
            ${
              status === "connected"
                ? `<button class="mini-btn" data-act="file" title="Envoyer un fichier">${ICONS.send}</button>
                   <button class="mini-btn" data-act="notify" title="Envoyer une notification">${ICONS.bell}</button>`
                : ""
            }
            ${
              peer.trusted
                ? `<button class="mini-btn" data-act="forget" title="Oublier cet appareil">${ICONS.trash}</button>`
                : ""
            }
          </div>
        </div>`;
      })
      .join("");
  }

  function renderTransfers() {
    const list = [...state.transfers.values()].sort((a, b) => b.started_at - a.started_at).slice(0, 8);
    if (!list.length) {
      $("transfers").innerHTML = "";
      return;
    }
    $("transfers").innerHTML = list
      .map((t) => {
        const percent = t.size ? Math.min(100, Math.round((t.transferred / t.size) * 100)) : 0;
        const fillClass = t.status === "done" ? "done" : t.status === "error" ? "error" : "";
        const arrow = t.direction === "out" ? "→" : "←";
        const peer = t.peer_name || "appareil";
        const stateLabel =
          t.status === "done"
            ? `${humanSize(t.size)} · terminé`
            : t.status === "error"
            ? `échec ${t.error ? "· " + esc(t.error) : ""}`
            : `${humanSize(t.transferred)} / ${humanSize(t.size)} · ${percent}%`;
        const download =
          t.direction === "in" && t.status === "done"
            ? `<a class="dl" href="/api/file/${esc(t.id)}?t=${encodeURIComponent(token)}" download>Télécharger</a>`
            : `<span>${esc(timeAgo(t.started_at))}</span>`;
        return `<div class="transfer ${t.status === "error" ? "error" : ""}">
          <div class="transfer-top">
            <span class="transfer-dir ${t.direction}">${arrow}</span>
            <span class="transfer-name" title="${esc(t.name)}">${esc(t.name)}</span>
            <span class="transfer-size">${esc(peer)}</span>
          </div>
          <div class="progress"><div class="progress-fill ${fillClass}" style="width:${percent}%"></div></div>
          <div class="transfer-bottom"><span>${stateLabel}</span>${download}</div>
        </div>`;
      })
      .join("");
  }

  function renderActivities() {
    const items = state.activities || [];
    $("activity-count").textContent = String(items.length);
    if (!items.length) {
      $("activities").innerHTML = `<li class="empty">Rien à signaler pour l'instant.</li>`;
      return;
    }
    $("activities").innerHTML = items
      .slice(0, 40)
      .map((item) => {
        const glyph =
          { clipboard: "⧉", file: "↥", notification: "◉", connect: "◇", disconnect: "○", pairing: "⚿", handoff: "↗", input: "⌨", system: "•" }[
            item.kind
          ] || "•";
        return `<li class="act"><span class="act-icon ${esc(item.kind)}">${glyph}</span>
          <span class="act-text">${esc(item.text)}<span class="act-time">${clock(item.ts)} · ${esc(timeAgo(item.ts))}</span></span></li>`;
      })
      .join("");
  }

  function connectedPeers() {
    return state.peers.filter((p) => p.status === "connected");
  }

  function renderTargets() {
    const connected = connectedPeers();
    for (const id of ["drop-target", "keyboard-target", "screen-target"]) {
      const select = $(id);
      const previous = select.value;
      if (!connected.length) {
        select.innerHTML = `<option value="">Aucun appareil connecté</option>`;
        select.disabled = true;
        continue;
      }
      select.disabled = false;
      select.innerHTML = connected
        .map((p) => `<option value="${esc(p.id)}">${esc(p.name)} · ${esc(platformLabel(p.platform))}</option>`)
        .join("");
      if (connected.some((p) => p.id === previous)) select.value = previous;
    }
  }

  // ------------------------------------------------------------------ screen
  let screenTimer = null;
  let audioTimer = null;
  let audioCtx = null;
  let audioSeq = 0;
  // Horloge de l'hôte vue d'ici : sert à poser le son au bon instant sur l'image.
  const mediaClock = { offset: 0, known: false, samples: 0 };

  const mediaNow = () =>
    mediaClock.known ? performance.now() / 1000 - mediaClock.offset : performance.now() / 1000;

  function observeFrame(at) {
    if (!at) return;
    const local = performance.now() / 1000;
    const delta = local - at;
    if (!mediaClock.known) {
      mediaClock.offset = delta;
      mediaClock.known = true;
    } else {
      mediaClock.offset += 0.25 * (delta - mediaClock.offset);
    }
    mediaClock.samples += 1;
  }

  async function playAudio() {
    const screen = state.screen || {};
    if (!(screen.active && screen.role === "viewer" && screen.audio)) return;
    if (!audioCtx) {
      const Ctx = window.AudioContext || window.webkitAudioContext;
      if (!Ctx) return;
      audioCtx = new Ctx();
    }
    let response;
    try {
      response = await fetch(`/api/screen/audio?since=${audioSeq}`, {
        headers: headers(),
        cache: "no-store",
      });
    } catch {
      return;
    }
    if (response.status === 204 || !response.ok) return;
    let payload;
    try {
      payload = await response.json();
    } catch {
      return;
    }
    if (!payload || !payload.wav) return;
    audioSeq = payload.seq;
    let buffer;
    try {
      const bytes = Uint8Array.from(atob(payload.wav), (c) => c.charCodeAt(0)).buffer;
      buffer = await audioCtx.decodeAudioData(bytes);
    } catch {
      return;
    }
    if (!buffer) return;
    const delay = mediaClock.known ? payload.at - mediaNow() : 0.06;
    if (delay > 0.8) return; // trop en avance : le morceau suivant suffira
    const source = audioCtx.createBufferSource();
    source.buffer = buffer;
    source.connect(audioCtx.destination);
    source.start(audioCtx.currentTime + Math.max(0.005, delay));
  }

  function renderScreen() {
    const screen = state.screen || {};
    const stage = $("screen-stage");
    const image = $("screen-frame");
    const meta = $("screen-meta");
    if (!stage || !image) return;

    const watching = screen.active && screen.role === "viewer";
    const sharing = screen.active && screen.role === "host";
    let text = "";
    if (watching) {
      text = `${screen.peer_name || "Appareil"} · ${screen.width || 0}×${screen.height || 0}`;
      if (screen.control) text += " · contrôle actif";
      if (screen.audio) text += " · son";
    } else if (sharing) {
      text = `Partage en cours avec ${screen.peer_name || "un appareil"}`;
    } else if (screen.pending) {
      text = `Demande de ${screen.pending.peer_name || "un appareil"} : accepte-la sur l'appareil`;
    } else if (screen.error) {
      text = screen.error;
    } else if (screen.share_ready === false) {
      text = screen.audio_reason || "partage indisponible ici";
    }
    meta.textContent = text;

    const phone = $("phone-controls");
    if (phone) {
      const isPhone = Boolean(screen.android_serial) && watching;
      phone.hidden = !isPhone;
      for (const id of ["phone-back", "phone-home", "phone-recents", "phone-send"]) {
        const button = $(id);
        if (button) button.disabled = !screen.control;
      }
    }

    if (watching) {
      stage.hidden = false;
      if (!screenTimer) {
        audioSeq = 0;
        mediaClock.known = false;
        const refresh = async () => {
          if (!(state.screen && state.screen.active && state.screen.role === "viewer")) {
            clearInterval(screenTimer);
            screenTimer = null;
            return;
          }
          try {
            const response = await fetch(`/api/screen/frame?t=${encodeURIComponent(token)}`, {
              cache: "no-store",
            });
            if (!response.ok) return;
            observeFrame(Number(response.headers.get("X-Orbit-At") || 0));
            const blob = await response.blob();
            const url = URL.createObjectURL(blob);
            const previous = image.dataset.url;
            image.src = url;
            image.dataset.url = url;
            if (previous) URL.revokeObjectURL(previous);
          } catch {
            /* le prochain tour réessaiera */
          }
        };
        refresh();
        screenTimer = setInterval(refresh, 110);
        if (screen.audio) {
          playAudio();
          audioTimer = setInterval(playAudio, 120);
        }
      } else if (screen.audio && !audioTimer) {
        playAudio();
        audioTimer = setInterval(playAudio, 120);
      } else if (!screen.audio && audioTimer) {
        clearInterval(audioTimer);
        audioTimer = null;
      }
    } else {
      stage.hidden = true;
      image.removeAttribute("src");
      if (image.dataset.url) {
        URL.revokeObjectURL(image.dataset.url);
        delete image.dataset.url;
      }
      if (screenTimer) {
        clearInterval(screenTimer);
        screenTimer = null;
      }
      if (audioTimer) {
        clearInterval(audioTimer);
        audioTimer = null;
      }
    }
  }

  // ------------------------------------------------------------------ android
  function renderAndroid() {
    const android = state.android || {};
    const select = $("android-service");
    const list = $("android-known");
    if (!select || !list) return;
    const hint = $("android-hint");
    if (hint) {
      hint.textContent = android.ready
        ? "Débogage sans fil activé sur le téléphone : Orbit le trouve, l'appaire avec le code affiché, et le pilote — sans câble." +
          (android.stream ? " Vidéo fluide H.264 (15–30 i/s)." : " Vidéo PNG (~5 i/s) : installe ffmpeg pour la fluidité.")
        : android.reason || "adb introuvable : impossible de piloter un Android depuis cet appareil.";
    }

    const pairing = android.pairing || [];
    const previous = select.value;
    const options = pairing.map(
      (service) => `<option value="${esc(service.address)}">${esc(
        String(service.name || "").startsWith("adb-") ? "Téléphone en attente d'appairage" : service.name || "Téléphone"
      )} · ${esc(service.address)}</option>`
    );
    if (!options.length) {
      const free = (android.connect || []).map(
        (service) => `<option value="${esc(service.address)}">${esc(service.name || "Téléphone")} · déjà appairé</option>`
      );
      select.innerHTML = free.length ? free.join("") : `<option value="">Aucun téléphone en appairage</option>`;
    } else {
      select.innerHTML = options.join("");
    }
    if (previous && [...select.options].some((o) => o.value === previous)) select.value = previous;

    const devices = (android.devices || []).filter((device) => device.transport === "adb");
    if (!devices.length) {
      list.innerHTML = android.ready
        ? `<p class="empty">Aucun téléphone Android connu. Active « Débogage sans fil », touche « Associer avec un code », puis « Chercher un téléphone ».</p>`
        : "";
      return;
    }
    list.innerHTML = devices
      .map((device) => {
        const wireless = device.wireless || String(device.serial || "").includes(":");
        const label = { connected: "connecté", offline: "hors ligne", unpaired: "non autorisé" }[device.status] || device.status;
        const action =
          device.status === "connected"
            ? `<button class="btn" data-act="disconnect" data-peer="${esc(device.id)}">Déconnecter</button>`
            : wireless
            ? `<button class="btn primary" data-act="connect" data-address="${esc(device.serial || "")}">Connecter</button>`
            : `<span class="meta">à autoriser sur le téléphone</span>`;
        return `<div class="android-item">
          <div class="who"><b>${esc(device.name || device.serial)}</b><span>${esc(label)} · ${wireless ? "sans fil" : "USB"} · ${esc(device.serial || "")}</span></div>
          ${action}
          ${wireless ? `<button class="mini-btn" data-act="forget" data-peer="${esc(device.id)}" title="Oublier ce téléphone">${ICONS.trash}</button>` : ""}
        </div>`;
      })
      .join("");
  }

  function renderSettingsInputs() {
    const settings = state.settings || {};
    $("input-name").value = state.device.name || "";
    $("input-dir").value = settings.receive_dir || "";
    $("set-clipboard").checked = settings.clipboard_sync !== false;
    $("set-notify").checked = settings.notifications !== false;
    $("toggle-clipboard").checked = settings.clipboard_sync !== false;
  }

  // ------------------------------------------------------------------ pairing
  function showPairing(event) {
    pairingPeer = event.peer ? event.peer.id : null;
    const peer = event.peer || {};
    const digits = String(event.sas || "").padStart(6, "0");
    $("pairing-title").textContent = peer.name || "Nouvel appareil";
    $("pairing-code").textContent = `${digits.slice(0, 3)} ${digits.slice(3)}`;
    $("pairing-note").textContent = `${platformLabel(peer.platform)} · ${peer.host || "réseau local"} — ce code est dérivé de la clé partagée, il ne transite jamais.`;
    $("pairing-overlay").hidden = false;
  }

  // ------------------------------------------------------------------ invité
  async function openGuest() {
    const result = await api("guest.link");
    if (!result.ok) {
      toast(result.error || "Impossible de créer le lien", "error");
      return;
    }
    $("guest-url").value = result.url;
    $("guest-overlay").hidden = false;
    const qr = $("qr-wrap");
    qr.innerHTML = `<img alt="QR code du lien invité" src="/api/qr.svg?url=${encodeURIComponent(result.url)}&t=${encodeURIComponent(token)}">`;
    const img = qr.querySelector("img");
    img.addEventListener("error", () => {
      qr.innerHTML = `<div class="qr-placeholder">QR indisponible — utilise le lien</div>`;
    });
  }

  // ------------------------------------------------------------------ uploads
  function uploadOne(file, peerId, targetSelectId) {
    return new Promise((resolve) => {
      const peer = peerId || $(targetSelectId)?.value || "";
      if (!peer) {
        toast("Aucun appareil connecté", "error");
        resolve();
        return;
      }
      const query = new URLSearchParams({ name: file.name, peer });
      const xhr = new XMLHttpRequest();
      xhr.open("POST", `/api/upload?${query.toString()}`);
      xhr.setRequestHeader("X-Orbit-Token", token);
      xhr.setRequestHeader("Content-Type", "application/octet-stream");
      xhr.upload.onprogress = (event) => {
        if (!event.lengthComputable) return;
        const percent = Math.round((event.loaded / event.total) * 100);
        toast(`Envoi de « ${file.name} » : ${percent}%`);
      };
      xhr.onload = () => {
        let payload = {};
        try {
          payload = JSON.parse(xhr.responseText);
        } catch (_) {
          payload = {};
        }
        if (!payload.ok) toast(payload.error || "Envoi impossible", "error");
        else toast(`« ${file.name} » envoyé`, "ok");
        resolve();
      };
      xhr.onerror = () => {
        toast("Envoi impossible", "error");
        resolve();
      };
      xhr.send(file);
    });
  }

  async function uploadFiles(files, peerId = null) {
    const list = [...files];
    if (!list.length) return;
    const peer = peerId || $("drop-target").value;
    if (!peer) {
      toast("Connecte d'abord un appareil", "error");
      return;
    }
    for (const file of list) {
      await uploadOne(file, peer, "drop-target");
    }
  }

  // ------------------------------------------------------------------ events
  function bind() {
    $("btn-clip-send").addEventListener("click", async () => {
      const text = $("clipboard-input").value;
      if (!text.trim()) {
        toast("Écris d'abord quelque chose");
        return;
      }
      const result = await api("clipboard.push", { text });
      if (result.ok) toast(`Envoyé à ${result.sent} appareil${result.sent > 1 ? "s" : ""}`, "ok");
      else toast(result.error || "Envoi impossible", "error");
    });

    $("btn-clip-grab").addEventListener("click", async () => {
      const result = await api("clipboard.copy");
      if (result.ok && result.text) {
        $("clipboard-input").value = result.text;
        toast("Presse-papiers récupéré", "ok");
      } else {
        toast(result.error || "Presse-papiers indisponible", "error");
      }
    });

    $("toggle-clipboard").addEventListener("change", async (event) => {
      await api("settings.update", { settings: { clipboard_sync: event.target.checked } });
    });

    $("btn-screen-ask").addEventListener("click", async () => {
      const peer = $("screen-target").value;
      if (!peer) {
        toast("Aucun appareil connecté", "error");
        return;
      }
      const control = $("screen-control").checked;
      const audio = $("screen-audio").checked;
      const result = await api("screen.request", { peer, control, audio });
      if (result.ok) {
        toast("Demande envoyée : accepte-la sur l'autre appareil");
      } else {
        toast(result.error || "Demande refusée", "error");
      }
      loadState();
    });

    $("screen-frame").addEventListener("click", async (event) => {
      const screen = state.screen || {};
      if (!screen.control) {
        toast("Active « Contrôle » pour piloter cet écran", "error");
        return;
      }
      const rect = event.currentTarget.getBoundingClientRect();
      if (!rect.width || !rect.height) return;
      const x = (event.clientX - rect.left) / rect.width;
      const y = (event.clientY - rect.top) / rect.height;
      const result = await api("control.send", { mode: "click", x, y });
      if (!result.ok) toast(result.error || "Commande refusée", "error");
    });

    $("btn-screen-stop").addEventListener("click", async () => {
      await api("screen.stop");
      loadState();
    });

    $("btn-android-find").addEventListener("click", async () => {
      const button = $("btn-android-find");
      button.disabled = true;
      const result = await api("android.discover");
      button.disabled = false;
      if (!result.ok) {
        toast(result.error || "Découverte impossible", "error");
        return;
      }
      const found = (result.pairing || []).length + (result.connect || []).length;
      toast(
        found
          ? `${found} téléphone${found > 1 ? "s" : ""} repéré${found > 1 ? "s" : ""}`
          : result.mdns || "Aucun téléphone : ouvre « Débogage sans fil » sur le téléphone",
        found ? "ok" : ""
      );
      loadState();
    });

    $("btn-android-pair").addEventListener("click", async () => {
      const address = $("android-service").value;
      const code = $("android-code").value.replace(/\s+/g, "");
      if (!address) {
        toast("Cherche d'abord un téléphone en appairage", "error");
        return;
      }
      if (!/^\d{6}$/.test(code)) {
        toast("Le code fait 6 chiffres, affiché sur le téléphone", "error");
        return;
      }
      const button = $("btn-android-pair");
      button.disabled = true;
      const result = await api("android.pair", { address, code });
      button.disabled = false;
      if (result.ok) {
        toast(`Appairé : ${result.name || result.serial}`, "ok");
        $("android-code").value = "";
      } else {
        toast(result.error || "Appairage refusé", "error");
      }
      loadState();
    });

    $("android-known").addEventListener("click", async (event) => {
      const button = event.target.closest("button[data-act]");
      if (!button) return;
      const action = button.dataset.act;
      button.disabled = true;
      let result;
      if (action === "disconnect") result = await api("android.disconnect", { peer: button.dataset.peer });
      else if (action === "forget") result = await api("android.forget", { peer: button.dataset.peer });
      else result = await api("android.connect", { address: button.dataset.address });
      button.disabled = false;
      if (!result.ok) toast(result.error || "Commande refusée", "error");
      else if (action === "connect") toast("Téléphone reconnecté", "ok");
      loadState();
    });

    async function phoneControl(extra) {
      const result = await api("control.send", extra);
      if (!result.ok) toast(result.error || "Commande refusée", "error");
      return result;
    }

    $("phone-back").addEventListener("click", () => phoneControl({ mode: "back" }));
    $("phone-home").addEventListener("click", () => phoneControl({ mode: "home" }));
    $("phone-recents").addEventListener("click", () =>
      phoneControl({ mode: "key", keys: ["recents"] }));
    const phoneSend = () => {
      const field = $("phone-text");
      const value = field.value;
      if (!value) return;
      phoneControl({ mode: "text", text: value }).then(() => {
        field.value = "";
      });
    };
    $("phone-send").addEventListener("click", phoneSend);
    $("phone-text").addEventListener("keydown", (event) => {
      if (event.key === "Enter") {
        event.preventDefault();
        phoneSend();
      }
    });

    $("btn-cast-find").addEventListener("click", async () => {
      const button = $("btn-cast-find");
      const list = $("cast-found");
      button.disabled = true;
      list.innerHTML = '<span class="meta">Recherche sur le Wi-Fi…</span>';
      const result = await api("cast.scan");
      button.disabled = false;
      const found = result.found || [];
      if (!result.ok) {
        toast(result.error || "Recherche impossible", "error");
        list.innerHTML = "";
        return;
      }
      list.innerHTML = found.length
        ? found.map((host) => `<button class="chip" type="button" data-host="${host}">${host}</button>`).join("")
        : '<span class="meta">Aucun téléphone : ouvre Orbit Cast sur le téléphone et vérifie le Wi-Fi.</span>';
      if (!found.length) toast("Aucun téléphone trouvé", "");
    });

    $("cast-found").addEventListener("click", (event) => {
      const chip = event.target.closest("button[data-host]");
      if (!chip) return;
      $("cast-host").value = chip.dataset.host;
      $("cast-code").focus();
    });

    $("btn-cast-connect").addEventListener("click", async () => {
      const host = $("cast-host").value.trim();
      const code = $("cast-code").value.replace(/\s+/g, "");
      if (!host) {
        toast("Adresse du téléphone manquante", "error");
        return;
      }
      if (!/^\d{6}$/.test(code)) {
        toast("Le code fait 6 chiffres, affiché sur le téléphone", "error");
        return;
      }
      const button = $("btn-cast-connect");
      button.disabled = true;
      const result = await api("cast.connect", { host, code });
      button.disabled = false;
      if (result.ok) {
        toast(`Écran connecté${result.audio ? " avec le son" : ""}`, "ok");
        $("cast-code").value = "";
      } else {
        toast(result.error || "Connexion refusée", "error");
      }
      loadState();
    });

    $("btn-notify").addEventListener("click", async () => {
      const title = $("notify-title").value.trim() || "Orbit";
      const body = $("notify-body").value.trim();
      const result = await api("notify.send", { title, body });
      if (result.ok) {
        toast("Notification envoyée", "ok");
        $("notify-body").value = "";
      } else toast(result.error || "Envoi impossible", "error");
    });

    $("btn-handoff").addEventListener("click", async () => {
      const url = $("handoff-url").value.trim();
      if (!url) return;
      const result = await api("handoff.send", { url });
      if (result.ok) toast("Lien ouvert là-bas", "ok");
      else toast(result.error || "Échec du Handoff", "error");
    });

    $("btn-type").addEventListener("click", async () => {
      const peer = $("keyboard-target").value;
      const text = $("keyboard-text").value;
      if (!peer || !text) return;
      const result = await api("input.text", { peer, text });
      if (result.ok) {
        toast("Texte envoyé", "ok");
        $("keyboard-text").value = "";
      } else toast(result.error || "Envoi impossible", "error");
    });

    $("keyboard-text").addEventListener("keydown", (event) => {
      if (event.key === "Enter") {
        event.preventDefault();
        $("btn-type").click();
      }
    });

    $("keys").addEventListener("click", async (event) => {
      const button = event.target.closest(".key");
      if (!button) return;
      const peer = $("keyboard-target").value;
      if (!peer) {
        toast("Aucun appareil connecté", "error");
        return;
      }
      await api("input.key", { peer, key: button.dataset.key });
    });

    // dépôt de fichiers
    const dropzone = $("dropzone");
    const fileInput = $("file-input");
    dropzone.addEventListener("click", () => fileInput.click());
    fileInput.addEventListener("change", () => {
      uploadFiles(fileInput.files);
      fileInput.value = "";
    });
    for (const type of ["dragenter", "dragover"]) {
      dropzone.addEventListener(type, (event) => {
        event.preventDefault();
        dropzone.classList.add("dragover");
      });
    }
    for (const type of ["dragleave", "drop"]) {
      dropzone.addEventListener(type, (event) => {
        event.preventDefault();
        dropzone.classList.remove("dragover");
      });
    }
    dropzone.addEventListener("drop", (event) => {
      if (event.dataTransfer?.files?.length) uploadFiles(event.dataTransfer.files);
    });
    window.addEventListener("dragover", (event) => event.preventDefault());
    window.addEventListener("drop", (event) => event.preventDefault());

    // appareils
    $("peers").addEventListener("click", async (event) => {
      const button = event.target.closest("[data-act]");
      const card = event.target.closest("[data-peer]");
      if (!card) return;
      const peerId = card.dataset.peer;
      const peer = state.peers.find((p) => p.id === peerId);
      if (!peer) return;
      if (!button) return;
      const action = button.dataset.act;
      if (action === "file") {
        const picker = document.createElement("input");
        picker.type = "file";
        picker.multiple = true;
        picker.addEventListener("change", () => uploadFiles(picker.files, peerId));
        picker.click();
      } else if (action === "notify") {
        const body = window.prompt(`Message à envoyer à ${peer.name} :`, "");
        if (body !== null) {
          const result = await api("notify.send", { peer: peerId, title: "Orbit", body });
          if (result.ok) toast("Notification envoyée", "ok");
          else toast(result.error || "Échec", "error");
        }
      } else if (action === "forget") {
        if (!window.confirm(`Oublier ${peer.name} ? Il faudra réappairer.`)) return;
        await api("peer.forget", { peer: peerId });
        toast(`${peer.name} oublié`);
      }
    });

    $("form-connect").addEventListener("submit", async (event) => {
      event.preventDefault();
      const value = $("connect-address").value.trim();
      if (!value) return;
      const [host, port] = value.split(":");
      const result = await api("peer.connect", { host, port: port ? Number(port) : undefined });
      if (!result.ok) toast(result.error || "Connexion impossible", "error");
      else toast("Connexion en cours…");
      $("connect-address").value = "";
    });

    $("btn-rescan").addEventListener("click", async () => {
      await api("discovery.announce");
      toast("Recherche sur le réseau local…");
    });

    // appairage
    $("btn-pair-accept").addEventListener("click", async () => {
      if (!pairingPeer) return;
      const result = await api("pair.confirm", { peer: pairingPeer, accept: true });
      $("pairing-overlay").hidden = true;
      if (!result.ok) toast(result.error || "Appairage impossible", "error");
      else toast("Appareil appairé", "ok");
    });
    $("btn-pair-refuse").addEventListener("click", async () => {
      if (pairingPeer) await api("pair.confirm", { peer: pairingPeer, accept: false });
      $("pairing-overlay").hidden = true;
    });

    // invité
    $("btn-guest").addEventListener("click", openGuest);
    $("btn-guest-close").addEventListener("click", () => ($("guest-overlay").hidden = true));
    $("btn-guest-new").addEventListener("click", openGuest);
    $("btn-guest-copy").addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText($("guest-url").value);
        toast("Lien copié", "ok");
      } catch (_) {
        $("guest-url").select();
        document.execCommand("copy");
        toast("Lien copié", "ok");
      }
    });

    // réglages
    $("btn-settings").addEventListener("click", () => {
      renderSettingsInputs();
      $("settings-overlay").hidden = false;
    });
    $("btn-settings-close").addEventListener("click", () => ($("settings-overlay").hidden = true));
    $("btn-settings-save").addEventListener("click", async () => {
      const result = await api("settings.update", {
        settings: {
          receive_dir: $("input-dir").value.trim(),
          clipboard_sync: $("set-clipboard").checked,
          notifications: $("set-notify").checked,
        },
      });
      $("settings-note").textContent = result.ok ? "Enregistré." : result.error || "Erreur";
      if (result.ok) toast("Réglages enregistrés", "ok");
    });
    $("btn-rename").addEventListener("click", async () => {
      const result = await api("device.rename", { name: $("input-name").value.trim() });
      if (result.ok) toast("Nom mis à jour", "ok");
      else toast(result.error || "Échec", "error");
    });

    for (const id of ["pairing-overlay", "guest-overlay", "settings-overlay"]) {
      $(id).addEventListener("click", (event) => {
        if (event.target === $(id)) $(id).hidden = true;
      });
    }
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape") {
        for (const id of ["pairing-overlay", "guest-overlay", "settings-overlay"]) $(id).hidden = true;
      }
    });
  }

  // ------------------------------------------------------------------ SSE
  function connectEvents() {
    const source = new EventSource(`/api/events?t=${encodeURIComponent(token)}`);
    const types = [
      "state",
      "peers",
      "transfer",
      "activity",
      "pairing",
      "pairing-end",
      "clipboard",
      "notification",
      "settings",
      "device",
      "handoff",
      "input",
      "file-received",
    ];
    source.addEventListener("state", (event) => {
      try {
        applyState(JSON.parse(event.data));
      } catch (_) {}
    });
    for (const type of types) {
      if (type === "state") continue;
      source.addEventListener(type, (event) => {
        let payload;
        try {
          payload = JSON.parse(event.data);
        } catch (_) {
          return;
        }
        handleEvent(payload);
      });
    }
    source.onerror = () => {
      // le navigateur retente seul ; on rafraîchit l'état au retour
      setTimeout(loadState, 2500);
    };
  }

  function handleEvent(event) {
    switch (event.type) {
      case "peers":
        state.peers = event.peers || [];
        renderPeers();
        renderTargets();
        renderSelf();
        break;
      case "transfer": {
        const transfer = event.transfer;
        if (!transfer || !transfer.id) return;
        state.transfers.set(transfer.id, transfer);
        renderTransfers();
        break;
      }
      case "file-received":
        toast(`« ${event.transfer?.name || "fichier"} » reçu`, "ok");
        break;
      case "activity":
        state.activities = [event.item, ...state.activities].slice(0, 80);
        renderActivities();
        break;
      case "pairing":
        showPairing(event);
        break;
      case "pairing-end":
        $("pairing-overlay").hidden = true;
        pairingPeer = null;
        break;
      case "clipboard":
        $("clipboard-meta").textContent =
          `${event.direction === "in" ? "Reçu" : "Envoyé"} · ${event.length} car. · ${timeAgo(Date.now() / 1000)}`;
        break;
      case "notification":
        toast(`${event.peer?.name || "Appareil"} : ${event.title}${event.body ? " — " + event.body : ""}`);
        break;
      case "settings":
        state.settings = event.settings || state.settings;
        renderSettingsInputs();
        break;
      case "device":
        state.device = { ...state.device, ...event.device };
        renderSelf();
        break;
      default:
        break;
    }
  }

  async function loadState() {
    try {
      const response = await fetch("/api/state", { headers: { "X-Orbit-Token": token } });
      if (!response.ok) {
        toast("Session expirée : relance `orbit start`", "error");
        return;
      }
      applyState(await response.json());
    } catch (_) {
      // passager
    }
  }

  bind();
  loadState();
  connectEvents();
  setInterval(() => {
    renderActivities();
  }, 30000);
})();
