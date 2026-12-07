# Dolomiti Energia per Home Assistant

Integrazione **non ufficiale** che legge le bollette di luce e gas dall'area clienti
[MyDolomiti](https://mydolomiti.dolomitienergia.it).

> Progetto amatoriale, non affiliato né supportato da Dolomiti Energia.
> Il portale può cambiare in qualsiasi momento e rompere l'integrazione.
> Usala solo con il tuo account.

## Sensori

| Sensore | Descrizione |
|---|---|
| Ultima bolletta | Importo dell'ultima bolletta (luce o gas) |
| Ultima bolletta luce | Importo dell'ultima bolletta della luce |
| Ultima bolletta gas | Importo dell'ultima bolletta del gas |
| Importo da pagare | Somma delle bollette non pagate |
| Bollette non pagate | Numero di bollette non pagate |
| Prossima scadenza | Data della prossima bolletta da pagare (con importo negli attributi) |
| Fatturato anno corrente | Totale delle bollette dell'anno |

Gli attributi riportano numero, periodo, scadenza, stato e tipo di fornitura.
I dati vengono aggiornati ogni 6 ore.

## Installazione

### Marketplace / HACS
1. Marketplace → ⋮ → **Repository personalizzati**
2. URL: `https://github.com/axel80-hassos/ha-dolomiti-energia`, categoria **Integrazione**
3. Installa **Dolomiti Energia** e riavvia Home Assistant

### Manuale
Copia `custom_components/dolomiti_energia/` in `/config/custom_components/` e riavvia.

## Configurazione

Impostazioni → Dispositivi e servizi → Aggiungi integrazione → **Dolomiti Energia**,
poi inserisci email e password di MyDolomiti.

L'accesso con Google **non è supportato**: serve un account con email e password.

## Se qualcosa non torna

Impostazioni → Dispositivi e servizi → Dolomiti Energia → ⋮ → **Scarica diagnostica**.
Il file mostra solo la *struttura* dei dati (dati personali oscurati): allegalo a una issue.

Per i log dettagliati aggiungi a `configuration.yaml`:

```yaml
logger:
  logs:
    custom_components.dolomiti_energia: debug
```

## Licenza

MIT
