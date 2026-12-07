"""Client per l'area clienti MyDolomiti (login Azure B2C + API agw)."""

from __future__ import annotations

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
    }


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
            except (DolomitiApiError, aiohttp.ClientError, ValueError, KeyError) as err:
                _LOGGER.warning("Login su %s non riuscito: %s", host, err)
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
        if self._refresh_token:
            try:
                await self._token_request(
                    {"grant_type": "refresh_token", "refresh_token": self._refresh_token}
                )
                return
            except (DolomitiAuthError, DolomitiApiError, aiohttp.ClientError, ValueError):
                _LOGGER.debug("Refresh token scaduto, nuovo login")
                self._refresh_token = None
        await self.login()

    # ------------------------------ API ------------------------------------
    async def _get(self, path: str, params: dict | None = None, _retry: bool = True) -> Any:
        await self._ensure_token()
        try:
            async with self._session.get(
                f"{API_BASE}{path}",
                params={"profile": PROFILE, **(params or {})},
                headers={
                    "Authorization": f"Bearer {self._access_token}",
                    "Accept": "application/json",
                    "Origin": ORIGIN,
                    "Referer": ORIGIN + "/",
                    "User-Agent": USER_AGENT,
                },
            ) as resp:
                if resp.status == 401 and _retry:
                    self._access_token = None
                    self._refresh_token = None
                    return await self._get(path, params, _retry=False)
                if resp.status == 401:
                    raise DolomitiAuthError("Accesso alle API negato")
                if resp.status >= 400:
                    raise DolomitiApiError(f"{path}: HTTP {resp.status}")
                return await resp.json(content_type=None)
        except aiohttp.ClientError as err:
            raise DolomitiApiError(f"Errore di rete: {err}") from err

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

    async def get_favourite_consumption_raw(self) -> Any:
        cf = await self.get_fiscal_code()
        try:
            return await self._get(f"/secure/supply/{cf}/meter2g/favourite/consumption")
        except DolomitiApiError as err:
            _LOGGER.debug("Consumi non disponibili: %s", err)
            return None
