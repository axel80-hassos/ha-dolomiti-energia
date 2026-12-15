/*
 * Dolomiti Energia - Storico bollette
 * Card per Home Assistant registrata automaticamente dall'integrazione.
 *
 *   type: custom:dolomiti-bills-card
 *   title: Storico bollette luce      (facoltativo)
 *   fornitura: luce                   (luce | gas | tutte, default tutte)
 *   entity: sensor.dolomiti_energia_storico_bollette   (facoltativo)
 *   utenza: Via Roma 12               (facoltativo, con più utenze: solo quelle di quell'indirizzo)
 */
const DEFAULT_ENTITY = "sensor.dolomiti_energia_storico_bollette";

class DolomitiBillsCard extends HTMLElement {
  setConfig(config) {
    this._config = { entity: DEFAULT_ENTITY, fornitura: "tutte", ...config };
    this._openYears = null;
    this._busy = new Set();
    if (!this.shadowRoot) this.attachShadow({ mode: "open" });
  }

  set hass(hass) {
    this._hass = hass;
    const st = hass.states[this._config.entity];
    const key = st ? st.last_updated : "missing";
    if (key === this._key) return;
    this._key = key;
    this._render();
  }

  getCardSize() {
    return 8;
  }

  getGridOptions() {
    return { columns: 12, min_columns: 6 };
  }

  static getStubConfig() {
    return { entity: DEFAULT_ENTITY, fornitura: "tutte" };
  }

  // ---------- formattazione ----------
  _eur(v) {
    if (v === null || v === undefined || isNaN(Number(v))) return "—";
    return Number(v).toLocaleString("it-IT", { minimumFractionDigits: 2, maximumFractionDigits: 2 }) + " €";
  }

  _date(s) {
    if (!s) return "—";
    const [y, m, d] = String(s).split("-");
    return d && m && y ? `${d}-${m}-${y}` : s;
  }

  _esc(s) {
    return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  }

  // ---------- dati ----------
  _bills() {
    const st = this._hass && this._hass.states[this._config.entity];
    const list = (st && st.attributes.bollette) || [];
    const f = String(this._config.fornitura || "tutte").toLowerCase();
    const u = String(this._config.utenza || "").trim().toLowerCase();
    return list.filter(
      (b) =>
        (f === "tutte" || b.fornitura === f) &&
        (!u || String(b.utenza || "").toLowerCase() === u || String(b.utenza_id || "").toLowerCase() === u)
    );
  }

  _byYear(bills) {
    const years = {};
    for (const b of bills) {
      const y = b.anno || "Altro";
      (years[y] = years[y] || []).push(b);
    }
    return Object.keys(years)
      .sort((a, b) => String(b).localeCompare(String(a)))
      .map((y) => ({ year: y, bills: years[y], total: years[y].reduce((s, b) => s + (b.riportata ? 0 : Number(b.importo) || 0), 0) }));
  }

  // ---------- disegno ----------
  _render() {
    if (!this.shadowRoot || !this._config) return;
    const st = this._hass && this._hass.states[this._config.entity];
    const f = String(this._config.fornitura || "tutte").toLowerCase();
    const base = f === "luce" ? "Storico bollette luce" : f === "gas" ? "Storico bollette gas" : "Storico bollette Dolomiti";
    const title = this._config.title || (this._config.utenza ? `${base} – ${this._config.utenza}` : base);

    let body;
    if (!st) {
      body = `<div class="empty">Entità <b>${this._esc(this._config.entity)}</b> non trovata.<br>Serve l'integrazione Dolomiti Energia v0.5.0 o successiva.</div>`;
    } else {
      const groups = this._byYear(this._bills());
      if (this._openYears === null) this._openYears = new Set(groups.length ? [String(groups[0].year)] : []);
      body = groups.length
        ? groups.map((g) => this._year(g, f)).join("")
        : `<div class="empty">Nessuna bolletta disponibile.</div>`;
    }

    this.shadowRoot.innerHTML = `
      <style>${DolomitiBillsCard.styles}</style>
      <ha-card>
        <div class="title">${this._esc(title)}</div>
        <div class="list">${body}</div>
      </ha-card>`;

    this.shadowRoot.querySelectorAll("details").forEach((el) =>
      el.addEventListener("toggle", () => {
        const y = el.dataset.year;
        el.open ? this._openYears.add(y) : this._openYears.delete(y);
      })
    );
    this.shadowRoot.querySelectorAll("button[data-num]").forEach((btn) =>
      btn.addEventListener("click", () => this._pdf(btn.dataset.num, btn.dataset.dl === "1", btn, btn.dataset.file))
    );
  }

  _year(g, f) {
    const n = g.bills.length;
    const open = this._openYears.has(String(g.year)) ? "open" : "";
    return `
      <details data-year="${this._esc(g.year)}" ${open}>
        <summary>${this._esc(g.year)} · ${n} ${n === 1 ? "bolletta" : "bollette"} · ${this._eur(g.total)}</summary>
        ${g.bills.map((b) => this._bill(b, f)).join("")}
      </details>`;
  }

  _bill(b, f) {
    const icon = b.fornitura === "gas" ? "mdi:fire" : "mdi:flash";
    const badge = f === "tutte" ? `<ha-icon class="kind ${b.fornitura}" icon="${icon}"></ha-icon>` : "";
    const state = b.pagata ? `<span class="ok">${this._esc(b.stato)}</span>` : `<span class="due">${this._esc(b.stato)}</span>`;
    const num = this._esc(b.numero);
    const file = this._esc(this._fileName(b));
    return `
      <div class="bill">
        <div class="info">
          <div class="head">${badge}${this._esc(b.periodo || this._date(b.emissione))} · ${this._eur(b.importo)}</div>
          ${b.utenza && !this._config.utenza ? `<div class="sub utenza"><ha-icon icon="mdi:home-outline"></ha-icon> ${this._esc(b.utenza)}</div>` : ""}
          <div class="sub">Emessa: ${this._date(b.emissione)} · Scadenza: ${this._date(b.scadenza)} · Stato: ${state}</div>
          ${b.riportata ? `<div class="sub carry">Sotto 20 €: importo riportato nella bolletta successiva, non conteggiato nel totale</div>` : ""}
        </div>
        <div class="actions">
          <button data-num="${num}" data-file="${file}" data-dl="0">Apri PDF</button>
          <button data-num="${num}" data-file="${file}" data-dl="1">Scarica PDF</button>
        </div>
      </div>`;
  }

  // ---------- PDF ----------
  _fileName(b) {
    // Stesso nome del server: AAAA-MM-GG-bolletta-<luce|gas>-dolomiti-<numero>.pdf
    const num = String(b.numero || "").replace(/[^A-Za-z0-9_-]+/g, "-").replace(/^-+|-+$/g, "") || "bolletta";
    const kind = b.fornitura === "gas" ? "gas" : "luce";
    const m = /^(\d{4}-\d{2}-\d{2})/.exec(String(b.emissione || ""));
    return (m ? m[1] + "-" : "") + "bolletta-" + kind + "-dolomiti-" + num + ".pdf";
  }

  async _pdf(numero, download, btn, fileName) {
    const key = numero + download;
    if (this._busy.has(key)) return;
    this._busy.add(key);
    const label = btn.textContent;
    btn.textContent = download ? "Download…" : "Caricamento…";
    btn.disabled = true;
    const path = `/api/dolomiti_energia/bill/${encodeURIComponent(numero)}`;
    const saveAs = /^[A-Za-z0-9_.-]{1,160}\.pdf$/.test(String(fileName || "")) ? fileName : `Bolletta_${numero}.pdf`;
    try {
      if (download) {
        try {
          // Link firmato: funziona anche nell'app Android, con il nome vero del file
          await this._downloadSigned(path, saveAs);
          return;
        } catch (_e) { /* si prova il download di riserva */ }
      }
      const resp = await this._hass.fetchWithAuth(path, { cache: "no-store" });
      if (!resp.ok) throw new Error((await resp.text()) || `HTTP ${resp.status}`);
      const pdf = await resp.blob();
      if (download) {
        const url = URL.createObjectURL(new Blob([pdf], { type: "application/pdf" }));
        const a = document.createElement("a");
        a.href = url;
        a.download = saveAs;
        this.shadowRoot.appendChild(a);
        a.click();
        a.remove();
        setTimeout(() => URL.revokeObjectURL(url), 120000);
      } else {
        await this._viewPdfWithPdfJs(pdf, numero, saveAs);
      }
    } catch (err) {
      this._notify(err);
    } finally {
      btn.textContent = label;
      btn.disabled = false;
      this._busy.delete(key);
    }
  }

  async _downloadSigned(path, filename) {
    // HA signs this exact same-origin path using the current user's session.
    // Never log, persist or share the temporary signature.
    let timer;
    let result;
    try {
      result = await Promise.race([
        this._hass.callWS({type: "auth/sign_path", path: path + "?download=1", expires: 120}),
        new Promise((_, reject) => {
          timer = setTimeout(() => reject(new Error("Timeout firma URL")), 15000);
        })
      ]);
    } finally { clearTimeout(timer); }
    if (!result || typeof result.path !== "string" || !result.path.startsWith("/")) {
      throw new Error("URL firmato non valido");
    }
    const url = new URL(result.path, window.location.origin);
    if (url.origin !== window.location.origin || url.pathname !== path ||
        url.searchParams.get("download") !== "1" || !url.searchParams.get("authSig")) {
      throw new Error("URL firmato non valido");
    }
    const anchor = document.createElement("a");
    anchor.href = url.pathname + url.search;
    anchor.download = filename;
    anchor.rel = "noreferrer";
    anchor.referrerPolicy = "no-referrer";
    anchor.style.display = "none";
    this.shadowRoot.appendChild(anchor);
    try { anchor.click(); } finally { anchor.remove(); }
  }

  async _loadPdfJs() {
    // pdf.js 4.10.38 (Apache-2.0) is bundled with the integration and served by
    // Home Assistant itself: no CDN, works offline, no third-party code in HA's origin.
    if (!DolomitiBillsCard._pdfJsPromise) {
      DolomitiBillsCard._pdfJsPromise = import(
        "/dolomiti_energia/pdfjs/pdf.min.mjs?v=4.10.38"
      ).then((pdfjs) => {
        pdfjs.GlobalWorkerOptions.workerSrc =
          "/dolomiti_energia/pdfjs/pdf.worker.min.mjs?v=4.10.38";
        return pdfjs;
      }).catch((error) => {
        DolomitiBillsCard._pdfJsPromise = null;
        throw error;
      });
    }
    return DolomitiBillsCard._pdfJsPromise;
  }

  async _viewPdfWithPdfJs(pdfBlob, invoiceNumber, fileName) {
    // Native dialog stays in the same Android WebView; no external browser,
    // no blob: navigation and no publicly accessible file URL.
    if (this._pdfViewerDialog && this._pdfViewerDialog.open) {
      this._pdfViewerDialog.close();
    }
    const host = document.createElement("div");
    const root = host.attachShadow({ mode: "open" });
    const style = document.createElement("style");
    style.textContent = [
      "dialog{box-sizing:border-box;width:min(96vw,950px);height:min(94dvh,1050px);",
      "max-width:96vw;max-height:94vh;padding:0;border:1px solid var(--divider-color);",
      "border-radius:12px;background:var(--card-background-color,#fff);",
      "color:var(--primary-text-color,#222);box-shadow:0 12px 42px #0005}",
      "dialog::backdrop{background:#0009}",
      ".panel{height:100%;display:flex;flex-direction:column;min-height:0}",
      ".top{display:flex;align-items:center;justify-content:space-between;",
      "gap:12px;padding:11px 14px;border-bottom:1px solid var(--divider-color)}",
      ".heading{font-weight:600;font-size:1em;overflow-wrap:anywhere}",
      ".controls{display:flex;align-items:center;justify-content:center;gap:8px;",
      "padding:9px;border-bottom:1px solid var(--divider-color);flex-wrap:wrap}",
      "button{border:1px solid var(--divider-color);border-radius:8px;",
      "background:var(--secondary-background-color,#f5f5f5);",
      "color:var(--primary-text-color,#222);font:inherit;min-width:38px;",
      "min-height:40px;padding:6px 12px;cursor:pointer}",
      "button:disabled{opacity:.45;cursor:wait}",
      ".scroll{flex:1;min-height:0;overflow:auto;background:#7773;text-align:center;",
      "padding:10px;box-sizing:border-box}",
      "canvas{display:block;margin:0 auto;max-width:none;background:white;box-shadow:0 2px 8px #0003}",
      ".status{padding:7px 12px;font-size:.85em;color:var(--secondary-text-color)}",
      "@media(max-width:480px){.top{padding:7px 10px}.controls{gap:5px;padding:6px}",
      "button{padding:5px 9px;min-width:35px}.scroll{padding:4px}}"
    ].join("");
    const dialog = document.createElement("dialog");
    const panel = document.createElement("div");
    panel.className = "panel";
    const top = document.createElement("div");
    top.className = "top";
    const heading = document.createElement("div");
    heading.className = "heading";
    heading.textContent = fileName ? String(fileName).replace(/\.pdf$/i, "") : "Bolletta Dolomiti " + invoiceNumber;
    const close = document.createElement("button");
    close.type = "button";
    close.textContent = "Chiudi";
    close.addEventListener("click", () => dialog.close());
    top.append(heading, close);

    const controls = document.createElement("div");
    controls.className = "controls";
    const makeButton = (text, handler) => {
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = text;
      button.addEventListener("click", handler);
      return button;
    };
    const prev = makeButton("‹", () => { if (pageNumber > 1 && !busy) { pageNumber--; void render(); } });
    const indicator = document.createElement("span");
    indicator.textContent = "—";
    const next = makeButton("›", () => {
      if (pdfDocument && pageNumber < pdfDocument.numPages && !busy) {
        pageNumber++;
        void render();
      }
    });
    const minus = makeButton("−", () => {
      if (!busy && zoom > 0.6) { zoom = Math.max(0.6, zoom - 0.2); void render(); }
    });
    const plus = makeButton("+", () => {
      if (!busy && zoom < 2.4) { zoom = Math.min(2.4, zoom + 0.2); void render(); }
    });
    controls.append(prev, indicator, next, minus, plus);

    const scroll = document.createElement("div");
    scroll.className = "scroll";
    const canvas = document.createElement("canvas");
    scroll.appendChild(canvas);
    const status = document.createElement("div");
    status.className = "status";
    status.setAttribute("role", "status");
    status.textContent = "Caricamento visualizzatore PDF…";
    panel.append(top, controls, scroll, status);
    dialog.appendChild(panel);
    root.append(style, dialog);
    document.body.appendChild(host);
    this._pdfViewerDialog = dialog;

    let pdfDocument = null;
    let loadingTask = null;
    let pageNumber = 1;
    let zoom = 1;
    let busy = false;
    let closed = false;
    let renderTask = null;

    const render = async () => {
      if (closed || busy || !pdfDocument) return;
      busy = true;
      prev.disabled = next.disabled = minus.disabled = plus.disabled = true;
      status.textContent = "Rendering pagina…";
      try {
        const page = await pdfDocument.getPage(pageNumber);
        if (closed) return;
        const base = page.getViewport({ scale: 1 });
        const fit = Math.min(1.8, Math.max(0.4, (scroll.clientWidth - 18) / base.width));
        const viewport = page.getViewport({ scale: fit * zoom });
        const ratio = Math.min(window.devicePixelRatio || 1, 2);
        canvas.width = Math.ceil(viewport.width * ratio);
        canvas.height = Math.ceil(viewport.height * ratio);
        canvas.style.width = viewport.width + "px";
        canvas.style.height = viewport.height + "px";
        const context = canvas.getContext("2d", { alpha: false });
        if (!context) throw new Error("Canvas non disponibile");
        renderTask = page.render({
          canvasContext: context,
          viewport,
          transform: ratio === 1 ? undefined : [ratio, 0, 0, ratio, 0, 0]
        });
        await renderTask.promise;
        if (!closed) {
          indicator.textContent = pageNumber + " / " + pdfDocument.numPages;
          status.textContent = "Zoom " + Math.round(zoom * 100) + "%";
          scroll.scrollTop = 0;
        }
      } catch (error) {
        if (!closed) status.textContent = "Errore di rendering. Usa Scarica PDF.";
      } finally {
        busy = false;
        if (!closed) {
          prev.disabled = pageNumber <= 1;
          next.disabled = !pdfDocument || pageNumber >= pdfDocument.numPages;
          minus.disabled = zoom <= 0.6;
          plus.disabled = zoom >= 2.4;
        }
      }
    };

    dialog.addEventListener("close", () => {
      closed = true;
      if (renderTask) renderTask.cancel();
      if (loadingTask) void loadingTask.destroy();
      host.remove();
      if (this._pdfViewerDialog === dialog) this._pdfViewerDialog = null;
    }, { once: true });
    dialog.showModal();

    try {
      const pdfjs = await this._loadPdfJs();
      if (closed) return;
      status.textContent = "Caricamento fattura…";
      loadingTask = pdfjs.getDocument({
        data: new Uint8Array(await pdfBlob.arrayBuffer()),
        isEvalSupported: false,      // never compile code from document content
        enableXfa: false,
        disableAutoFetch: true
      });
      pdfDocument = await loadingTask.promise;
      if (closed) return;
      await render();
    } catch (_error) {
      if (!closed) {
        status.textContent =
          "Visualizzatore non disponibile o documento non leggibile. Chiudi e usa Scarica PDF.";
        status.style.color = "var(--error-color,#c33)";
      }
    }
  }

  _notify(err) {
    this.dispatchEvent(
      new CustomEvent("hass-notification", {
        detail: { message: `PDF non disponibile: ${err.message || err}` },
        bubbles: true,
        composed: true,
      })
    );
  }
}

DolomitiBillsCard.styles = `
  ha-card { padding: 16px; }
  .title { font-size: 1.6em; font-weight: 400; margin: 4px 0 12px; color: var(--primary-text-color); }
  .empty { color: var(--secondary-text-color); padding: 8px 0; }
  details { border-top: 1px solid var(--divider-color); padding: 10px 0; }
  details:first-of-type { border-top: none; }
  summary { cursor: pointer; font-weight: 600; color: var(--primary-text-color); list-style: none; }
  summary::-webkit-details-marker { display: none; }
  summary::before { content: "▸"; display: inline-block; width: 1.1em; transition: transform .15s; }
  details[open] summary::before { transform: rotate(90deg); }
  .bill { display: flex; align-items: center; justify-content: space-between; gap: 12px;
          padding: 10px 0; border-bottom: 1px solid var(--divider-color); }
  .bill:last-child { border-bottom: none; }
  .info { min-width: 0; }
  .head { font-weight: 500; color: var(--primary-text-color); display: flex; align-items: center; gap: 6px; }
  .sub { font-size: .85em; color: var(--secondary-text-color); margin-top: 2px; }
  .kind { --mdc-icon-size: 18px; }
  .kind.luce { color: #ffb300; }
  .kind.gas { color: #ff7043; }
  .ok { color: var(--success-color, #43a047); }
  .carry { font-style: italic; }
  .utenza { font-weight: 500; }
  .utenza ha-icon { --mdc-icon-size: 14px; vertical-align: -2px; }
  .due { color: var(--error-color, #e53935); font-weight: 600; }
  .actions { display: flex; gap: 8px; flex-shrink: 0; }
  button { background: var(--primary-color); color: var(--text-primary-color, #fff); border: none;
           border-radius: 6px; padding: 8px 12px; font: inherit; font-size: .9em; cursor: pointer; }
  button:hover { filter: brightness(1.1); }
  button:disabled { opacity: .6; cursor: wait; }
  @media (max-width: 500px) { .bill { flex-direction: column; align-items: flex-start; } }
`;

if (!customElements.get("dolomiti-bills-card")) {
  customElements.define("dolomiti-bills-card", DolomitiBillsCard);
  window.customCards = window.customCards || [];
  window.customCards.push({
    type: "dolomiti-bills-card",
    name: "Dolomiti Energia - Storico bollette",
    description: "Bollette luce e gas per anno, con apertura e download dei PDF",
  });
}
