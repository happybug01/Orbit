/* Page invitée d'Orbit : envoi de fichiers et de texte depuis n'importe quel navigateur. */
(() => {
  "use strict";
  const token = new URLSearchParams(location.search).get("t") || "";
  const $ = (id) => document.getElementById(id);

  function toast(message) {
    const node = $("toast");
    node.textContent = message;
    node.hidden = false;
    clearTimeout(node._timer);
    node._timer = setTimeout(() => (node.hidden = true), 3000);
  }

  async function loadState() {
    try {
      const response = await fetch(`/api/guest/state?t=${encodeURIComponent(token)}`);
      if (!response.ok) return;
      const data = await response.json();
      $("host").textContent = `Connecté à ${data.device?.name || "l'appareil"}`;
      $("clipboard").textContent = (data.clipboard || "").trim() || "—";
    } catch (_) {
      $("host").textContent = "Connexion perdue";
    }
  }

  function upload(file) {
    return new Promise((resolve) => {
      const row = document.createElement("div");
      row.className = "item";
      row.innerHTML = `<span class="name"></span><div class="bar"><div></div></div><span class="pct">0%</span>`;
      row.querySelector(".name").textContent = file.name;
      $("queue").appendChild(row);
      const fill = row.querySelector(".bar div");
      const pct = row.querySelector(".pct");

      const xhr = new XMLHttpRequest();
      xhr.open("POST", `/api/guest/upload?t=${encodeURIComponent(token)}&name=${encodeURIComponent(file.name)}`);
      xhr.setRequestHeader("Content-Type", "application/octet-stream");
      xhr.upload.onprogress = (event) => {
        if (!event.lengthComputable) return;
        const percent = Math.round((event.loaded / event.total) * 100);
        fill.style.width = `${percent}%`;
        pct.textContent = `${percent}%`;
      };
      xhr.onload = () => {
        let payload = {};
        try {
          payload = JSON.parse(xhr.responseText);
        } catch (_) {}
        if (payload.ok) {
          fill.style.width = "100%";
          pct.textContent = "envoyé";
          row.classList.add("done");
        } else {
          pct.textContent = "échec";
          row.classList.add("error");
        }
        resolve();
      };
      xhr.onerror = () => {
        pct.textContent = "échec";
        row.classList.add("error");
        resolve();
      };
      xhr.send(file);
    });
  }

  async function uploadAll(files) {
    for (const file of [...files]) await upload(file);
    toast("Fichier envoyé");
  }

  $("file").addEventListener("change", (event) => {
    uploadAll(event.target.files);
    event.target.value = "";
  });

  const drop = $("drop");
  for (const type of ["dragover", "dragenter"]) {
    drop.addEventListener(type, (event) => {
      event.preventDefault();
      drop.classList.add("over");
    });
  }
  for (const type of ["dragleave", "drop"]) {
    drop.addEventListener(type, (event) => {
      event.preventDefault();
      drop.classList.remove("over");
    });
  }
  drop.addEventListener("drop", (event) => {
    if (event.dataTransfer?.files?.length) uploadAll(event.dataTransfer.files);
  });

  $("send-text").addEventListener("click", async () => {
    const text = $("text").value;
    if (!text.trim()) return;
    $("send-text").disabled = true;
    try {
      const response = await fetch(`/api/guest/text?t=${encodeURIComponent(token)}`, {
        method: "POST",
        headers: { "Content-Type": "text/plain; charset=utf-8" },
        body: text,
      });
      const payload = await response.json();
      if (payload.ok) {
        $("text").value = "";
        toast("Texte envoyé");
        loadState();
      } else {
        toast(payload.error || "Envoi impossible");
      }
    } catch (_) {
      toast("Envoi impossible");
    } finally {
      $("send-text").disabled = false;
    }
  });

  $("refresh").addEventListener("click", loadState);
  $("copy").addEventListener("click", async () => {
    const text = $("clipboard").textContent;
    if (!text || text === "—") return;
    try {
      await navigator.clipboard.writeText(text);
      toast("Copié");
    } catch (_) {
      toast("Copie refusée par le navigateur");
    }
  });

  loadState();
  setInterval(loadState, 12000);
})();
