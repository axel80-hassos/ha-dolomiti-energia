"""Client per l'area clienti MyDolomiti (login Azure B2C + API agw)."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import re
import secrets
import time
from datetime import date, datetime
from typing import Any
from urllib.parse import parse_qs, urljoin, urlparse

import aiohttp
import yarl

from .const import (
    API_BASE,
    AUTH_HOSTS,
    CLIENT_ID,
    MAX_BILL_PAGES,
    ORIGIN,
    POLICY,
    PROFILE,
    REDIRECT_URI,
    SCOPE,
    TENANT,
    TENANT_PATH,
    USER_AGENT,
)

_LOGGER = logging.getLogger(__name__)

# Il portale a volte è lento: oltre questi tempi la richiesta viene abbandonata
# e ritentata all'aggiornamento successivo, senza bloccare Home Assistant.
REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=45, connect=15)
PDF_TIMEOUT = aiohttp.ClientTimeout(total=90, connect=15)

_CF_RE = re.compile(r"^[A-Z]{6}\d{2}[A-Z]\d{2}[A-Z]\d{3}[A-Z]$")
_SETTINGS_RE = re.compile(r"var SETTINGS\s*=\s*(\{.*?\});", re.DOTALL)
_INPUT_RE = re.compile(r"<input\b[^>]*>", re.IGNORECASE)
_ATTR_RE = re.compile(r"([\w-]+)\s*=\s*(?:\"([^\"]*)\"|'([^']*)')")


class DolomitiAuthError(Exception):
    """Credenziali errate o login non riuscito."""


class DolomitiApiError(Exception):
    """Errore di comunicazione con l'area clienti."""


# ---------------------------------------------------------------------------
#  Funzioni di supporto
# ---------------------------------------------------------------------------
def _pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)[:96]
    digest = hashlib.sha256(verifier.encode()).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
    return verifier, challenge


def _parse_login_fields(html: str) -> tuple[str, str]:
    """Trova gli id dei campi utente e password nella pagina di login B2C."""
    user_field, pwd_field = None, None
    html = re.sub(r"<script\b.*?</script>", " ", html, flags=re.DOTALL | re.IGNORECASE)
    for tag in _INPUT_RE.findall(html):
        attrs = {m[0].lower(): (m[1] or m[2]) for m in _ATTR_RE.findall(tag)}
        typ = attrs.get("type", "text").lower()
        ident = attrs.get("id") or attrs.get("name")
        if not ident or not re.fullmatch(r"[A-Za-z][\w\-]{0,60}", ident):
            continue
        if typ == "password" and pwd_field is None:
            pwd_field = ident
        elif typ in ("email", "text") and user_field is None:
            user_field = ident
    # Valori verificati sulla pagina di login MyDolomiti (dicembre 2026)
    return user_field or "signInName", pwd_field or "password"


def _find_first(obj: Any, pred) -> Any:
    """Ricerca ricorsiva del primo valore che soddisfa pred(chiave, valore)."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if pred(k, v):
                return v
        for v in obj.values():
            found = _find_first(v, pred)
            if found is not None:
                return found
    elif isinstance(obj, list):
        for v in obj:
            found = _find_first(v, pred)
            if found is not None:
                return found
    return None


def _find_bill_list(obj: Any) -> list[dict]:
    """Trova nella risposta la lista delle bollette."""
    if isinstance(obj, list) and obj and all(isinstance(x, dict) for x in obj):
        keys = {k.lower() for x in obj[:3] for k in x}
        if any("bill" in k or "amount" in k or "importo" in k for k in keys):
            return obj
    if isinstance(obj, dict):
        # preferisci chiavi con nome "bills"/"content"/"items"
        for name in ("bills", "content", "items", "data", "results"):
            for k, v in obj.items():
                if k.lower() == name:
                    found = _find_bill_list(v)
                    if found:
                        return found
        for v in obj.values():
            found = _find_bill_list(v)
            if found:
                return found
    if isinstance(obj, list):
        for v in obj:
            found = _find_bill_list(v)
            if found:
                return found
    return []


def _pick(d: dict, *names: str) -> Any:
    lower = {k.lower(): v for k, v in d.items()}
    for n in names:
        if n.lower() in lower and lower[n.lower()] not in (None, ""):
            return lower[n.lower()]
    return None


def parse_amount(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return round(float(value), 2)
    if isinstance(value, dict):
        return parse_amount(_pick(value, "value", "amount", "importo"))
    s = str(value).replace("€", "").replace("EUR", "").strip()
    if "," in s:
        s = s.replace(".", "").replace(",", ".")
    try:
        return round(float(s), 2)
    except ValueError:
        return None


def parse_date(value: Any) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        ts = value / 1000 if value > 10_000_000_000 else value
        return datetime.fromtimestamp(ts).date()
    s = str(value).strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%Y%m%d"):
        try:
            return datetime.strptime(s[:10], fmt).date()
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).date()
    except ValueError:
        return None


def classify_commodity(*values: Any) -> str | None:
    text = " ".join(str(v) for v in values if v).lower()
    if not text:
        return None
    if "gas" in text:
        return "gas"
    if re.search(r"luce|elettric|energia|energy|power|\bele\b|\bee\b|\bpod\b", text):
        return "luce"
    return None


def is_paid(status: Any, raw: dict) -> bool:
    paid_flag = _pick(raw, "paid", "isPaid", "pagata")
    if isinstance(paid_flag, bool):
        return paid_flag
    # MyDolomiti: "payable" = c'è ancora qualcosa da pagare
    payable = raw.get("payable")
    if isinstance(payable, bool) and str(status or "").upper() not in ("", "NOT_PAYED", "EXPIRED"):
        return not payable
    s = re.sub(r"[_\-]+", " ", str(status or "").lower())
    if any(w in s for w in ("non pag", "da pag", "unpaid", "not paid", "not payed", "notpaid", "scadut", "expired", "open")):
        return False
    return any(w in s for w in ("pagat", "paid", "payed", "saldat", "closed", "chius"))


def normalize_bill(raw: dict) -> dict:
    status = _pick(raw, "billStatus", "status", "stato", "paymentStatus")
    supply = _pick(raw, "supplyType", "commodity", "supplyOrServiceType", "serviceType", "supply")
    return {
        "number": _pick(raw, "billNumber", "number", "documentNumber", "numeroFattura", "id"),
        "amount": parse_amount(_pick(raw, "billAmount", "amount", "totalAmount", "total", "importo", "totale")),
        "due_date": parse_date(_pick(raw, "expirationDate", "dueDate", "scadenza", "dataScadenza")),
        "issue_date": parse_date(_pick(raw, "issueDate", "emissionDate", "documentDate", "dataEmissione", "billDate")),
        "period": _pick(raw, "shortBilledPeriod", "period", "billingPeriod", "competencePeriod", "periodo", "month", "description"),
        "period_from": parse_date(_pick(raw, "billedPeriodFrom", "periodFrom")),
        "period_to": parse_date(_pick(raw, "billedPeriodAt", "billedPeriodTo", "periodTo")),
        "status": status,
        "paid": is_paid(status, raw),
        "commodity": classify_commodity(supply, _pick(raw, "documentType", "podPdr")),
        # Per abbinare la bolletta alla fornitura (account con più utenze)
        "account": _pick(raw, "contractualAccount", "contractAccount", "contoContrattuale"),
        "pod": _first_point(raw),
    }


def _first_point(raw: dict) -> str | None:
    """POD/PDR della bolletta: può essere una stringa, una lista o dentro supplyPoints."""
    for key in ("podPdr", "pod", "pdr", "supplyPoint"):
        value = raw.get(key)
        if isinstance(value, list):
            value = value[0] if value else None
        if isinstance(value, dict):
            value = value.get("podPdr")
        if value:
            return str(value)
    points = raw.get("supplyPoints")
    if isinstance(points, list) and points and isinstance(points[0], dict):
        return points[0].get("podPdr")
    return None


_NUM_RE = re.compile(r"^-?\d{1,3}(?:[.\s]\d{3})*(?:,\d+)?$|^-?\d+(?:[.,]\d+)?$")
_VALUE_KEYS = ("value", "consumption", "consumo", "quantity", "quantita", "total", "totale",
               "smc", "kwh", "mc", "volume", "reading", "lettura", "f0", "amount")
_MONTH_KEYS = ("month", "mese", "period", "periodo", "date", "data", "label")
_DATE_KEYS = ("readingdate", "date", "data", "datalettura", "readdate", "day")


def _to_number(v: Any, thousands_dot: bool = False) -> float | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str) and _NUM_RE.match(v.strip()):
        s = v.strip().replace(" ", "")
        if "," in s:
            s = s.replace(".", "").replace(",", ".")
        elif s.count(".") > 1 or (thousands_dot and re.match(r"^\d{1,3}\.\d{3}$", s)):
            s = s.replace(".", "")  # letture: "3.566" = 3566
        try:
            return float(s)
        except ValueError:
            return None
    return None


def _value_of(d: dict, thousands_dot: bool = False) -> float | None:
    low = {k.lower(): v for k, v in d.items()}
    for key in _VALUE_KEYS:
        for k, v in low.items():
            if k == key or (key in k and "date" not in k and "month" not in k and "year" not in k):
                n = _to_number(v, thousands_dot)
                if n is not None:
                    return n
    return None


def _month_of(d: dict) -> int | None:
    low = {k.lower(): v for k, v in d.items()}
    for key in _MONTH_KEYS:
        if key in low:
            v = low[key]
            if isinstance(v, int) and 1 <= v <= 12:
                return v
            if isinstance(v, str):
                dt = parse_date(v)
                if dt:
                    return dt.month
                m = re.search(r"(?:^|\D)(\d{1,2})(?:\D|$)", v)
                if m and 1 <= int(m.group(1)) <= 12:
                    return int(m.group(1))
    return None


def _dict_lists(obj: Any):
    if isinstance(obj, list):
        if obj and all(isinstance(x, dict) for x in obj):
            yield obj
        for x in obj:
            yield from _dict_lists(x)
    elif isinstance(obj, dict):
        for v in obj.values():
            yield from _dict_lists(v)


def parse_monthly(obj: Any) -> dict[int, float]:
    """Consumi mensili -> {mese: valore}."""
    for lst in _dict_lists(obj):
        out: dict[int, float] = {}
        for d in lst:
            m, v = _month_of(d), _value_of(d)
            if m is not None and v is not None:
                out[m] = out.get(m, 0.0) + v
        if out:
            return out
    return {}


def parse_total(obj: Any) -> float | None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            kl = k.lower()
            if ("total" in kl or "totale" in kl or "annual" in kl) and not isinstance(v, (dict, list)):
                n = _to_number(v)
                if n is not None:
                    return n
        for v in obj.values():
            if isinstance(v, dict):
                n = parse_total(v)
                if n is not None:
                    return n
    return None


def parse_readings(obj: Any) -> list[tuple[date, float]]:
    """Letture contatore -> [(data, valore)] ordinate per data."""
    for lst in _dict_lists(obj):
        out = []
        for d in lst:
            low = {k.lower(): v for k, v in d.items()}
            dt = None
            for key in _DATE_KEYS:
                for k, v in low.items():
                    if key in k and isinstance(v, (str, int)) and not isinstance(v, bool):
                        dt = parse_date(v)
                        if dt:
                            break
                if dt:
                    break
            val = None
            for key in ("reading", "lettura", "f0", "index", "indice", "value", "valore"):
                for k, v in low.items():
                    if key in k and "date" not in k and "data" not in k and "type" not in k:
                        val = _to_number(v, thousands_dot=True)
                        if val is not None:
                            break
                if val is not None:
                    break
            if val is None:
                val = _value_of(d, thousands_dot=True)
            if dt and val is not None:
                out.append((dt, val))
        if out:
            return sorted(out)
    return []


def _extract_pdf(body: bytes) -> bytes:
    """Il PDF può arrivare grezzo, in base64 o dentro un JSON: gestisce tutti i casi."""
    if body[:5] == b"%PDF-":
        return body
    candidates: list[str] = []
    try:
        data = json.loads(body)
        found = _find_first(
            data,
            lambda k, v: isinstance(v, str) and len(v) > 100
            and k.lower() in ("file", "base64", "content", "document", "data", "pdf"),
        )
        if found:
            candidates.append(found)
    except ValueError:
        candidates.append(body.decode("ascii", "ignore"))
    for text in candidates:
        text = text.strip().strip('"')
        if text.startswith("data:"):
            text = text.split(",", 1)[-1]
        try:
            raw = base64.b64decode(text + "=" * (-len(text) % 4))
        except ValueError:
            continue
        if raw[:5] == b"%PDF-":
            return raw
    raise DolomitiApiError("Il portale non ha restituito un PDF")


def _it_num(s: str) -> float:
    return float(s.replace(".", "").replace(",", "."))


def parse_bill_prices(text: str) -> dict[str, Any] | None:
    """Ricava dal testo del PDF i prezzi unitari della bolletta (luce o gas).

    Restituisce costo variabile per unità (IVA inclusa), quota fissa mensile
    (IVA inclusa) e prezzo medio tutto compreso.
    """
    m = re.search(r"QUOTA PER CONSUMI\s+([\d.,]+)\s*(kWh|Smc)\s+([\d.,]+)\s*€/(?:kWh|Smc)", text)
    if not m:
        return None
    qty, unit, unit_price = _it_num(m.group(1)), m.group(2), _it_num(m.group(3))

    # Imposte per unità consumata (accisa, addizionale regionale gas)
    taxes = {}
    for name in ("accisa", "addizionale regionale"):
        t = re.search(name + r"[^\n]*?€/" + unit + r"\s+([\d.,]+)", text, re.IGNORECASE)
        if t:
            taxes[name] = _it_num(t.group(1))

    # IVA: per il gas può essere 10% e 22%; per ogni unità in più vale la più alta
    rates = [int(r) for r in re.findall(r"Iva\s+(\d+)%", text)]
    vat = max(rates) / 100 if rates else 0.0

    fixed = 0.0
    f = re.search(r"QUOTA FISSA\s+(\d+)\s*mes[ei]\s+([\d.,]+)\s*€/mese", text)
    if f:
        fixed += _it_num(f.group(2))
    p = re.search(r"quota potenza\s+([\d.,]+)\s*kW\s+(\d+)\s*mes[ei]\s+([\d.,]+)\s*€/kW/mese", text)
    if p:
        fixed += _it_num(p.group(1)) * _it_num(p.group(3))
    months = int(f.group(1)) if f else None

    total = re.search(r"TOTALE BOLLETTA\s+([\d.,]+)", text)
    total_val = _it_num(total.group(1)) if total else None

    variable_net = unit_price + sum(taxes.values())
    bands = _band_prices(text, unit, unit_price, sum(taxes.values()), vat)
    return {
        "unita": unit,
        "quantita": qty,
        "prezzo_consumi": round(unit_price, 6),
        "imposte": {k: round(v, 6) for k, v in taxes.items()},
        "iva": round(vat * 100),
        "costo_variabile": round(variable_net * (1 + vat), 4),
        "quota_fissa_mese": round(fixed * (1 + vat), 2) if f or p else None,
        "mesi": months,
        "totale_bolletta": total_val,
        "prezzo_medio": round(total_val / qty, 4) if total_val and qty else None,
        "fasce": bands,
    }


_ROW_RE = re.compile(r"^([^\d\n]+?)\s+((?:\d[\d.]*,\d+\s*)+)$")


def _band_prices(text: str, unit: str, unit_price: float, taxes: float, vat: float) -> dict[str, float]:
    """Costo di ogni kWh in più per fascia (offerte biorarie / multiorarie).

    Usa la tabella "FORMULA PREVISTA DALL'OFFERTA" (prezzo base, perdite,
    dispacciamento, ...) per la parte "vendita" di ogni fascia e ci aggiunge la
    quota rete e oneri, le imposte e l'IVA della bolletta. Con un'offerta
    monoraria restituisce {} (vale il costo variabile normale).
    """
    if unit != "kWh":
        return {}
    start = text.find("FORMULA PREVISTA DALL")
    if start < 0:
        return {}
    end = text.find("Formula:", start)
    block = text[start:end if end > start else start + 3000]

    header = re.search(r"^Fascia\s+(.+)$", block, re.MULTILINE)
    if not header:
        return {}
    cols = header.group(1).split()
    bands: list[str] = []
    for c in cols:
        if c in bands:
            break
        bands.append(c)
    if not bands or len(cols) % len(bands):
        return {}
    periods = len(cols) // len(bands)
    timed = [b for b in bands if b != "MONORARIA"]
    if len(timed) < 2:
        return {}

    sale = dict.fromkeys(bands, 0.0)
    for line in block[header.end():].splitlines():
        m = _ROW_RE.match(line.strip())
        if not m:
            continue
        values = [_it_num(v) for v in m.group(2).split()]
        if len(values) == len(bands) * periods:
            last = values[-len(bands):]
            for band, v in zip(bands, last):
                sale[band] += v
        elif len(values) == len(timed) * periods:
            for band, v in zip(timed, values[-len(timed):]):
                sale[band] += v
        elif len(values) in (periods, 1):
            for band in bands:
                sale[band] += values[-1]
        else:
            _LOGGER.debug("Riga prezzi non riconosciuta: %s", line)
            return {}

    # Quota rete e oneri per kWh: dalla riga "di cui" o per differenza
    rete = None
    q = text.find("QUOTA PER CONSUMI")
    if q >= 0:
        r = re.search(r"di cui spesa per la rete[^\n]*?([\d.,]+)\s*€/kWh", text[q:q + 600])
        if r:
            rete = _it_num(r.group(1))
        else:
            v = re.search(r"di cui spesa per vendita[^\n]*?([\d.,]+)\s*€/kWh", text[q:q + 600])
            if v:
                rete = unit_price - _it_num(v.group(1))
    if rete is None:
        return {}
    return {b: round((sale[b] + rete + taxes) * (1 + vat), 4) for b in timed if sale[b] > 0}


def pdf_text(pdf: bytes) -> str:
    """Estrae il testo dal PDF (da eseguire fuori dal loop di Home Assistant)."""
    import io

    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(pdf))
    return "\n".join(page.extract_text() or "" for page in reader.pages)


# ---------------------------------------------------------------------------
#  Client
# ---------------------------------------------------------------------------
class DolomitiEnergiaApi:
    """Accesso all'area clienti MyDolomiti."""

    def __init__(self, session: aiohttp.ClientSession, email: str, password: str) -> None:
        self._session = session
        self._email = email
        self._password = password
        self._access_token: str | None = None
        self._refresh_token: str | None = None
        self._expires_at = 0.0
        self._fiscal_code: str | None = None
        self._auth_host = AUTH_HOSTS[0]
        self._cookies: dict[str, str] = {}
        self._token_lock = asyncio.Lock()
        # Poche richieste alla volta: più veloce, ma senza sovraccaricare il portale
        self._slots = asyncio.Semaphore(4)

    # ------------------------- sessione salvata ---------------------------
    def export_session(self) -> dict[str, Any]:
        """Dati per riprendere la sessione dopo un riavvio (senza nuovo login)."""
        return {"refresh_token": self._refresh_token, "fiscal_code": self._fiscal_code,
                "auth_host": self._auth_host}

    def import_session(self, saved: dict[str, Any] | None) -> None:
        if not saved:
            return
        self._refresh_token = saved.get("refresh_token") or self._refresh_token
        self._fiscal_code = saved.get("fiscal_code") or self._fiscal_code
        if saved.get("auth_host") in AUTH_HOSTS:
            self._auth_host = saved["auth_host"]

    def _collect_cookies(self, resp: aiohttp.ClientResponse) -> None:
        """Salva i cookie di risposta (anche dei redirect) senza affidarsi al cookie jar."""
        for r in (*resp.history, resp):
            for header in r.headers.getall("Set-Cookie", []):
                pair = header.split(";", 1)[0]
                if "=" in pair:
                    name, value = pair.split("=", 1)
                    name = name.strip()
                    if value.strip() == "" or "expires=thu, 01 jan 1970" in header.lower():
                        self._cookies.pop(name, None)
                    else:
                        self._cookies[name] = value.strip()

    def _cookie_header(self) -> dict[str, str]:
        if not self._cookies:
            return {}
        return {"Cookie": "; ".join(f"{k}={v}" for k, v in self._cookies.items())}

    # ------------------------------ login ----------------------------------
    async def login(self) -> None:
        """Login completo con email e password (flusso B2C + PKCE).

        Prova prima il dominio personalizzato, poi quello standard b2clogin.
        """
        last_error: Exception | None = None
        for host in AUTH_HOSTS:
            try:
                await self._login_on_host(host)
                self._auth_host = host
                return
            except DolomitiAuthError:
                raise
            except (DolomitiApiError, aiohttp.ClientError, TimeoutError, ValueError, KeyError) as err:
                _LOGGER.warning("Login su %s non riuscito: %s", host, err or "il portale non risponde")
                last_error = err
        raise DolomitiApiError(str(last_error))

    async def _login_on_host(self, host: str) -> None:
        self._cookies = {}
        verifier, challenge = _pkce_pair()
        headers = {
            "User-Agent": USER_AGENT,
            "Accept-Language": "it-IT,it;q=0.9",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        }
        base = f"{host}/{TENANT}/{POLICY.lower()}"

        # 1) pagina di login
        async with self._session.get(
            f"{base}/oauth2/v2.0/authorize",
            timeout=REQUEST_TIMEOUT,
            params={
                "client_id": CLIENT_ID,
                "response_type": "code",
                "redirect_uri": REDIRECT_URI,
                "response_mode": "query",
                "scope": SCOPE,
                "state": secrets.token_urlsafe(16),
                "nonce": secrets.token_urlsafe(16),
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "prompt": "login",
            },
            headers=headers,
        ) as resp:
            self._collect_cookies(resp)
            html = await resp.text()
            login_page = str(resp.url)
            if resp.status != 200:
                raise DolomitiApiError(f"pagina di login HTTP {resp.status}")

        match = _SETTINGS_RE.search(html)
        if not match:
            raise DolomitiApiError("impostazioni di login non trovate (portale cambiato?)")
        settings = json.loads(match.group(1))
        csrf = settings["csrf"]
        trans_id = settings["transId"]
        tenant_path = TENANT_PATH
        hosts = settings.get("hosts") or {}
        if isinstance(hosts, str):
            try:
                hosts = json.loads(hosts)
            except ValueError:
                hosts = {}
        if isinstance(hosts, dict) and hosts.get("tenant"):
            tenant_path = hosts["tenant"]
        user_field, pwd_field = _parse_login_fields(html)
        page_host = f"{urlparse(login_page).scheme}://{urlparse(login_page).netloc}"
        _LOGGER.debug(
            "Login: host=%s campi=%s/%s cookie=%s", page_host, user_field, pwd_field, list(self._cookies)
        )

        # 2) invio credenziali
        # Stesso formato URL usato dal JavaScript di B2C (tx non ricodificato)
        self_asserted = yarl.URL(
            f"{page_host}{tenant_path}/SelfAsserted?tx={trans_id}&p={POLICY}", encoded=True
        )
        async with self._session.post(
            self_asserted,
            timeout=REQUEST_TIMEOUT,
            data={"request_type": "RESPONSE", user_field: self._email.strip(), pwd_field: self._password.strip()},
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "application/json, text/javascript, */*; q=0.01",
                "Accept-Language": "it-IT,it;q=0.9",
                **self._cookie_header(),
                "X-CSRF-TOKEN": csrf,
                "X-Requested-With": "XMLHttpRequest",
                "Referer": login_page,
                "Origin": page_host,
            },
        ) as resp:
            self._collect_cookies(resp)
            status = resp.status
            ctype = resp.headers.get("Content-Type", "")
            body = (await resp.text()).lstrip("\ufeff").strip()
        try:
            result = json.loads(body)
        except ValueError as err:
            snippet = re.sub(r"\s+", " ", body)[:300]
            jar = ", ".join(self._cookies) or "nessuno"
            raise DolomitiApiError(
                f"invio credenziali: HTTP {status} {ctype} - {snippet!r} | "
                f"campi={user_field}/{pwd_field} | tenant={tenant_path} | cookie: {jar}"
            ) from err
        if str(result.get("status")) != "200":
            raise DolomitiAuthError(result.get("message") or "Credenziali non valide")

        # 3) conferma e redirect verso redirect_uri?code=...
        url = f"{page_host}{tenant_path}/api/{settings.get('api', 'CombinedSigninAndSignup')}/confirmed"
        params: dict | None = {"rememberMe": "false", "csrf_token": csrf, "tx": trans_id, "p": POLICY}
        code = None
        for _ in range(6):
            async with self._session.get(
                url,
                params=params,
                timeout=REQUEST_TIMEOUT,
                headers={**headers, **self._cookie_header(), "Referer": login_page},
                allow_redirects=False,
            ) as resp:
                self._collect_cookies(resp)
                location = resp.headers.get("Location")
                status = resp.status
            if not location:
                raise DolomitiApiError(f"redirect di login mancante (HTTP {status})")
            location = urljoin(url, location)
            if location.startswith(REDIRECT_URI):
                query = parse_qs(urlparse(location).query)
                if "error" in query:
                    raise DolomitiAuthError(query.get("error_description", query["error"])[0])
                code = query.get("code", [None])[0]
                break
            url, params = location, None
        if not code:
            raise DolomitiApiError("codice di autorizzazione non ricevuto")

        # 4) token
        self._auth_host = page_host
        await self._token_request(
            {
                "grant_type": "authorization_code",
                "code": code,
                "code_verifier": verifier,
                "redirect_uri": REDIRECT_URI,
            }
        )

    async def _token_request(self, data: dict) -> None:
        payload = {"client_id": CLIENT_ID, "scope": SCOPE, **data}
        async with self._session.post(
            f"{self._auth_host}/{TENANT}/{POLICY.lower()}/oauth2/v2.0/token",
            data=payload,
            timeout=REQUEST_TIMEOUT,
            # Il client è registrato come SPA: il token va chiesto "cross-origin"
            headers={"User-Agent": USER_AGENT, "Origin": ORIGIN},
        ) as resp:
            status = resp.status
            result = await resp.json(content_type=None)
        token = result.get("access_token")
        if not token:
            msg = result.get("error_description") or result.get("error") or f"HTTP {status}"
            if data.get("grant_type") == "refresh_token":
                raise DolomitiAuthError(msg)
            raise DolomitiApiError(f"token non ricevuto: {msg[:300]}")
        self._access_token = token
        self._refresh_token = result.get("refresh_token") or self._refresh_token
        self._expires_at = time.time() + int(result.get("expires_in", 3600)) - 120

    async def _ensure_token(self) -> None:
        if self._access_token and time.time() < self._expires_at:
            return
        # Con le richieste in parallelo il token va rinnovato una volta sola
        async with self._token_lock:
            if self._access_token and time.time() < self._expires_at:
                return
            await self._renew_token()

    async def _renew_token(self) -> None:
        if self._refresh_token:
            try:
                await self._token_request(
                    {"grant_type": "refresh_token", "refresh_token": self._refresh_token}
                )
                return
            except (DolomitiAuthError, DolomitiApiError, aiohttp.ClientError, TimeoutError, ValueError):
                _LOGGER.debug("Refresh token scaduto, nuovo login")
                self._refresh_token = None
        await self.login()

    # ------------------------------ API ------------------------------------
    def _drop_token(self, used: str | None) -> None:
        """Token rifiutato: si butta (solo se nel frattempo non è già stato rinnovato)."""
        if used == self._access_token:
            self._access_token = None
            self._refresh_token = None

    async def _get(self, path: str, params: dict | None = None, _retry: bool = True) -> Any:
        await self._ensure_token()
        used = self._access_token
        try:
            async with self._slots, self._session.get(
                f"{API_BASE}{path}",
                timeout=REQUEST_TIMEOUT,
                params={"profile": PROFILE, **(params or {})},
                headers={
                    "Authorization": f"Bearer {self._access_token}",
                    "Accept": "application/json",
                    "Origin": ORIGIN,
                    "Referer": ORIGIN + "/",
                    "User-Agent": USER_AGENT,
                },
            ) as resp:
                if resp.status == 401:
                    self._drop_token(used)
                    if not _retry:
                        raise DolomitiAuthError("Accesso alle API negato")
                elif resp.status >= 400:
                    raise DolomitiApiError(f"{path}: HTTP {resp.status}")
                else:
                    return await resp.json(content_type=None)
        except TimeoutError as err:
            raise DolomitiApiError(f"{path}: il portale non risponde") from err
        except aiohttp.ClientError as err:
            raise DolomitiApiError(f"Errore di rete: {err}") from err
        # 401: nuovo tentativo con un token nuovo, fuori dal limite di richieste in corso
        return await self._get(path, params, _retry=False)

    async def get_fiscal_code(self) -> str:
        if self._fiscal_code:
            return self._fiscal_code
        data = await self._get("/secure/profile/customer")
        cf = _find_first(
            data,
            lambda k, v: isinstance(v, str) and ("fiscal" in k.lower() or "codicefiscale" in k.lower()),
        ) or _find_first(data, lambda k, v: isinstance(v, str) and bool(_CF_RE.match(v)))
        if not cf:
            raise DolomitiApiError("Codice fiscale non trovato nel profilo")
        self._fiscal_code = cf
        return cf

    async def get_bills_raw(self) -> list[dict]:
        cf = await self.get_fiscal_code()
        bills: list[dict] = []
        seen: set = set()
        for page in range(MAX_BILL_PAGES):
            data = await self._get(f"/secure/bill/{cf}", {"page": page})
            new = 0
            for raw in _find_bill_list(data):
                key = json.dumps(raw, sort_keys=True, default=str)
                if key not in seen:
                    seen.add(key)
                    bills.append(raw)
                    new += 1
            if new == 0 and page > 0:
                break
        return bills

    async def get_active_supplies(self) -> list[dict]:
        cf = await self.get_fiscal_code()
        data = await self._get(f"/secure/supply/{cf}/active")
        for lst in _dict_lists(data):
            keys = {k.lower() for x in lst[:2] for k in x}
            if "contractid" in keys or "podpdr" in keys:
                return lst
        return []

    @staticmethod
    def _unwrap(resp: Any) -> Any:
        """Le API rispondono {"message": ..., "data": {...}}: restituisce data."""
        if isinstance(resp, dict) and "data" in resp:
            return resp["data"]
        return resp

    @staticmethod
    def supply_ids(supply: dict) -> tuple[str | None, str | None, str | None]:
        account = _pick(supply, "contractualAccount")
        contract = _pick(supply, "contractId", "id")
        point = _pick(supply, "podPdr", "supplyPoint")
        if isinstance(point, list):
            point = point[0] if point else None
        return account, contract, point

    async def get_supply_details(self, supply: dict) -> dict:
        cf = await self.get_fiscal_code()
        account, contract, _ = self.supply_ids(supply)
        return self._unwrap(await self._get(f"/secure/supply/{cf}/{account}/{contract}")) or {}

    async def get_billed_consumption(self, supply: dict, year: int) -> dict:
        cf = await self.get_fiscal_code()
        account, contract, point = self.supply_ids(supply)
        resp = await self._get(
            f"/secure/supply/{cf}/{account}/{contract}/consumption",
            {"supplyPoint": point, "year": year},
        )
        return self._unwrap(resp) or {}

    async def get_meter_reads(self, supply: dict, year: int) -> list[dict]:
        """Letture contatore: [{"date": date, "f0".."f3": float, "type": str}]."""
        cf = await self.get_fiscal_code()
        account, contract, point = self.supply_ids(supply)
        resp = self._unwrap(
            await self._get(
                f"/secure/supply/{cf}/{account}/{contract}/meter-read",
                {"supplyPoint": point, "year": year},
            )
        ) or {}
        out = []
        for item in resp.get("meterRead") or []:
            raw_date = str(item.get("date", ""))
            dt = parse_date(f"{raw_date}/{year}") if raw_date.count("/") == 1 else parse_date(raw_date)
            if not dt:
                continue
            row: dict[str, Any] = {"date": dt, "type": item.get("readType")}
            for band in ("f0", "f1", "f2", "f3"):
                row[band] = _to_number(item.get(band), thousands_dot=True) or 0.0
            out.append(row)
        return sorted(out, key=lambda r: r["date"])

    async def get_meter2g(self, contract: str, rng: str, date_from: date) -> dict:
        cf = await self.get_fiscal_code()
        resp = await self._get(
            f"/secure/supply/{cf}/{contract}/meter2g/consumption",
            {"range": rng, "dateFrom": date_from.isoformat()},
        )
        return self._unwrap(resp) or {}

    async def get_payments(self) -> dict:
        cf = await self.get_fiscal_code()
        return self._unwrap(await self._get(f"/secure/payments/{cf}")) or {}

    async def get_bill_pdf(self, bill_url: str, _retry: bool = True) -> bytes:
        """Scarica il PDF di una bolletta dal suo billUrl (stesso metodo del sito)."""
        parsed = urlparse(urljoin(ORIGIN + "/", bill_url or ""))
        uuid = [p for p in parsed.path.split("/") if p][-1:] or [None]
        token = parse_qs(parsed.query).get("t", [None])[0]
        if not uuid[0]:
            raise DolomitiApiError("Link della bolletta non valido")
        await self._ensure_token()
        used = self._access_token
        try:
            async with self._slots, self._session.get(
                f"{API_BASE}/secure/garda/docs/{uuid[0]}",
                timeout=PDF_TIMEOUT,
                params={"t": token} if token else None,
                headers={
                    "Authorization": f"Bearer {self._access_token}",
                    "Accept": "application/pdf, application/json, */*",
                    "Origin": ORIGIN,
                    "Referer": ORIGIN + "/",
                    "User-Agent": USER_AGENT,
                },
            ) as resp:
                if resp.status == 401 and _retry:
                    self._drop_token(used)
                    body = None
                elif resp.status >= 400:
                    raise DolomitiApiError(f"PDF bolletta: HTTP {resp.status}")
                else:
                    body = await resp.read()
        except TimeoutError as err:
            raise DolomitiApiError("PDF bolletta: il portale non risponde") from err
        except aiohttp.ClientError as err:
            raise DolomitiApiError(f"Errore di rete: {err}") from err
        if body is None:
            return await self.get_bill_pdf(bill_url, _retry=False)
        return _extract_pdf(body)

    async def get_favourite_consumption_raw(self) -> Any:
        cf = await self.get_fiscal_code()
        try:
            return await self._get(f"/secure/supply/{cf}/meter2g/favourite/consumption")
        except DolomitiApiError as err:
            _LOGGER.debug("Consumi non disponibili: %s", err)
            return None
