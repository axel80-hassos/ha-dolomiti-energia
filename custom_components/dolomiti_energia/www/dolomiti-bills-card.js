/*
 * Dolomiti Energia - Storico bollette
 * Card per Home Assistant registrata automaticamente dall'integrazione.
 *
 *   type: custom:dolomiti-bills-card
 *   title: Storico bollette luce      (facoltativo)
 *   fornitura: luce                   (luce | gas | tutte, default tutte)
 *   entity: sensor.dolomiti_energia_storico_bollette   (facoltativo)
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
    return list.filter((b) => f === "tutte" || b.fornitura === f);
  }

  _byYear(bills) {
    const years = {};
    for (const b of bills) {
      const y = b.anno || "Altro";
      (years[y] = years[y] || []).push(b);
    }
    return Object.keys(years)
      .sort((a, b) => String(b).localeCompare(String(a)))
      .map((y) => ({ year: y, bills: years[y], total: years[y].reduce((s, b) => s + (Number(b.importo) || 0), 0) }));
  }

  // ---------- disegno ----------
  _render() {
    if (!this.shadowRoot || !this._config) return;
    const st = this._hass && this._hass.states[this._config.entity];
    const f = String(this._config.fornitura || "tutte").toLowerCase();
    const title = this._config.title || (f === "luce" ? "Storico bollette luce" : f === "gas" ? "Storico bollette gas" : "Storico bollette Dolomiti");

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
      btn.addEventListener("click", () => this._pdf(btn.dataset.num, btn.dataset.dl === "1", btn))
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
    return `
      <div class="bill">
        <div class="info">
          <div class="head">${badge}${this._esc(b.periodo || this._date(b.emissione))} · ${this._eur(b.importo)}</div>
          <div class="sub">Emessa: ${this._date(b.emissione)} · Scadenza: ${this._date(b.scadenza)} · Stato: ${state}</div>
        </div>
        <div class="actions">
          <button data-num="${num}" data-dl="0">Apri PDF</button>
          <button data-num="${num}" data-dl="1">Scarica PDF</button>
        </div>
      </div>`;
  }

  // ---------- PDF ----------
  async _pdf(numero, download, btn) {
    if (this._busy.has(numero + download)) return;
    this._busy.add(numero + download);
    const label = btn.textContent;
    btn.textContent = "Attendere…";
    btn.disabled = true;
    // App Android di Home Assistant: non sa passare un blob: ad altre app,
    // quindi le diamo un link firmato temporaneo e ci pensa il suo gestore download
    if (window.externalApp) {
      try {
        const base = `/api/dolomiti_energia/bill/${encodeURIComponent(numero)}?download=1`;
        const res = await this._hass.callWS({ type: "auth/sign_path", path: base, expires: 120 });
        window.location.href = this._hass.hassUrl(res.path);
      } catch (err) {
        this._notify(err);
      } finally {
        btn.textContent = label;
        btn.disabled = false;
        this._busy.delete(numero + download);
      }
      return;
    }
    // La finestra va aperta subito, altrimenti il browser la blocca come popup
    const win = download ? null : window.open("", "_blank");
    try {
      const resp = await this._hass.fetchWithAuth(
        `/api/dolomiti_energia/bill/${encodeURIComponent(numero)}${download ? "?download=1" : ""}`
      );
      if (!resp.ok) throw new Error((await resp.text()) || `HTTP ${resp.status}`);
      const blob = await resp.blob();
      const url = URL.createObjectURL(new Blob([blob], { type: "application/pdf" }));
      if (download) {
        const cd = resp.headers.get("Content-Disposition") || "";
        const m = cd.match(/filename="([^"]+)"/);
        const a = document.createElement("a");
        a.href = url;
        a.download = m ? m[1] : `Bolletta_${numero}.pdf`;
        document.body.appendChild(a);
        a.click();
        a.remove();
      } else if (win) {
        win.location.href = url;
      } else {
        window.open(url, "_blank");
      }
      setTimeout(() => URL.revokeObjectURL(url), 120000);
    } catch (err) {
      if (win) win.close();
      this._notify(err);
    } finally {
      btn.textContent = label;
      btn.disabled = false;
      this._busy.delete(numero + download);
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
