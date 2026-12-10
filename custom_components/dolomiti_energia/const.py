"""Costanti per l'integrazione Dolomiti Energia."""

from datetime import timedelta

DOMAIN = "dolomiti_energia"

# Valori letti dalla configurazione pubblica di mydolomiti.dolomitienergia.it
AUTH_HOSTS = (
    "https://mydolomiti-login.dolomitienergia.it",
    "https://dolomitienergiab2cprod.b2clogin.com",
)
TENANT = "dolomitienergiab2cprod.onmicrosoft.com"
POLICY = "B2C_1A_signin"
TENANT_PATH = f"/{TENANT}/{POLICY}"
CLIENT_ID = "eb382094-e1b5-40d0-8bc9-aea1de0a76c7"
REDIRECT_URI = "https://mydolomiti.dolomitienergia.it"
ORIGIN = "https://mydolomiti.dolomitienergia.it"
API_BASE = "https://agw.dolomitienergia.it/api"
# Permesso richiesto dal sito per leggere le API (privatearea: https://{authPath}/private/api/read)
API_SCOPE = f"https://{TENANT}/private/api/read"
SCOPE = f"openid offline_access {API_SCOPE}"
PROFILE = "Retail"

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)

# L'area clienti aggiorna i dati poche volte al giorno: non serve interrogarla spesso.
UPDATE_INTERVAL = timedelta(hours=6)
MAX_BILL_PAGES = 6

# Le bollette sotto questa soglia non vengono addebitate: l'importo passa nella
# bolletta successiva della stessa fornitura (che quindi lo comprende già).
CARRY_OVER_THRESHOLD = 20.0
