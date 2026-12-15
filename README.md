# Dolomiti Energia per Home Assistant

Integrazione **non ufficiale** che legge le bollette di luce e gas dall'area clienti
[MyDolomiti](https://mydolomiti.dolomitienergia.it).

> Progetto amatoriale, non affiliato né supportato da Dolomiti Energia.
> Il portale può cambiare in qualsiasi momento e rompere l'integrazione.
> Usala solo con il tuo account.

![Scheda Luce](https://raw.githubusercontent.com/axel80-hassos/ha-dolomiti-energia/main/docs/luce.png)

## Sensori

### Bollette
| Sensore | Descrizione |
|---|---|
| Ultima bolletta / luce / gas | Importo, con periodo, scadenza e stato negli attributi |
| Importo da pagare | Somma delle bollette non pagate (con pagamenti scaduti e rateizzazioni) |
| Bollette non pagate | Numero di bollette non pagate |
| Prossima scadenza / luce / gas | Data della prossima scadenza (anche con addebito automatico RID/SEPA), con importo negli attributi |
| Fatturato anno corrente | Totale bollette dell'anno |
| Spesa luce / gas anno corrente | Totale dell'anno separato per fornitura |
| Costo medio mensile luce / gas | Media al mese degli ultimi 12 mesi |

### Luce – contatore 2G
| Sensore | Descrizione |
|---|---|
| Consumo luce mese corrente | kWh del mese (giorno per giorno negli attributi), per il pannello Energia |
| Consumo luce mese precedente | kWh del mese scorso |
| Consumo luce ultimo giorno | kWh dell'ultimo giorno disponibile, ora per ora negli attributi |
| Consumo luce settimana | kWh della settimana, giorno per giorno negli attributi |
| Consumo luce medio giornaliero | Media giornaliera del mese |
| Picco potenza ultimo giorno / mese | kW massimi e fascia oraria |

### Luce – consumi fatturati e letture
| Sensore | Descrizione |
|---|---|
| Consumo luce anno (fatturato) | kWh dell'anno, mese per mese negli attributi, con l'anno precedente per il confronto |
| Consumo luce ultimo mese fatturato | kWh dell'ultimo mese, con F1/F2/F3 |
| Consumo luce F1 / F2 / F3 anno | kWh per fascia oraria |
| Lettura contatore luce | Somma F1+F2+F3 (le singole fasce sono disattivate di default) |

### Gas
| Sensore | Descrizione |
|---|---|
| Consumo gas anno | Smc dell'anno, mese per mese negli attributi, con l'anno precedente per il confronto |
| Consumo gas ultimo mese | Smc dell'ultimo mese fatturato |
| Lettura contatore gas | Ultima lettura, per il pannello Energia |
| Consumo gas anno in kWh | Smc × potere calorifico / 3,6 |

### Contratti
| Sensore | Descrizione |
|---|---|
| Offerta luce / gas | Nome dell'offerta, dettagli del contratto negli attributi |
| Scadenza offerta luce / gas | Fine delle condizioni economiche |
| Potenza contrattuale / disponibile | kW del contatore luce |

### Storico bollette
| Sensore | Descrizione |
|---|---|
| Storico bollette | Numero di bollette; l'elenco completo e i totali per anno sono negli attributi |

### Prezzi (letti dal PDF dell'ultima bolletta)
| Sensore | Descrizione |
|---|---|
| Costo luce al kWh | Costo di ogni kWh in più: consumi + accisa, IVA inclusa, senza quote fisse (ideale per ricariche auto e stime). Nell'attributo `storico` il prezzo di ogni bolletta degli ultimi 2 anni, per il grafico dell'andamento |
| Quota fissa luce | Quote fisse mensili (vendita, rete, potenza), IVA inclusa |
| Prezzo medio luce | Totale bolletta / kWh, tutto compreso |
| Costo luce F1 / F2 / F3 / F23 al kWh | Solo con offerte biorarie o multiorarie: costo di ogni kWh in più per fascia, tutto compreso come sopra |
| Costo gas al Smc / Quota fissa gas / Prezzo medio gas | Gli stessi valori per il gas |

### Più utenze con lo stesso account
Se nell'area clienti hai più forniture dello stesso tipo (ad esempio due contatori luce
in due case), l'integrazione crea **un dispositivo per ogni utenza**, ad esempio
*Luce – Via Roma 12*, con ultima bolletta, prossima scadenza, spesa dell'anno, consumi,
letture, contatore 2G, prezzi e contratto di quella fornitura. Le bollette vengono
abbinate all'utenza giusta tramite il conto contrattuale.

I sensori del dispositivo principale restano gli stessi: i totali (spesa dell'anno,
costo medio) sommano tutte le utenze, mentre consumi, contratto e prezzi sono quelli
della prima fornitura. Con una sola luce e un solo gas non cambia nulla.

## Card "Storico bollette" con PDF

L'integrazione registra in automatico la card `custom:dolomiti-bills-card`
(non serve aggiungere risorse alla plancia):

```yaml
type: custom:dolomiti-bills-card
title: Storico bollette luce   # facoltativo
fornitura: luce                # luce | gas | tutte
utenza: Via Roma 12            # facoltativo: con più utenze, solo quelle di quell'indirizzo
```

Mostra le bollette raggruppate per anno, con i pulsanti **Apri PDF** e **Scarica PDF**.
I PDF vengono scaricati dall'area clienti solo quando servono, passando da
Home Assistant con il tuo login, e archiviati in **Media** (`dolomiti/fatture/`).

I dati vengono aggiornati ogni 6 ore. I consumi orari del contatore 2G arrivano con 1-2 giorni di ritardo.

All'avvio di Home Assistant l'integrazione mostra subito gli ultimi dati salvati e
aggiorna dal portale in background, così non rallenta l'avvio anche quando MyDolomiti
è lento.

## Plancia di esempio

Nella cartella [`esempi`](esempi/plancia.yaml) trovi una plancia completa con le schede **Luce** e **Gas**,
pronta da copiare.

**Ti serve:** la card [ApexCharts](https://github.com/RomRider/apexcharts-card) per i grafici.
Installala dal Marketplace/HACS (cerca `apexcharts-card`) e poi ricarica la pagina con Ctrl+F5.
La card dello storico bollette è già inclusa nell'integrazione.

**Come si usa:**
1. Impostazioni → Plance → **Aggiungi plancia** → *Nuova plancia da zero*
2. Apri la nuova plancia → matita ✏️ → ⋮ → **Editor di configurazione grezza**
3. Cancella tutto, incolla il contenuto di [`esempi/plancia.yaml`](esempi/plancia.yaml) e salva

I nomi dei sensori sono quelli creati da Home Assistant in italiano. Se un riquadro resta vuoto,
controlla il nome giusto in Impostazioni → Dispositivi e servizi → Dolomiti Energia → entità.

| Luce | Gas |
|---|---|
| ![Luce](https://raw.githubusercontent.com/axel80-hassos/ha-dolomiti-energia/main/docs/luce.png) | ![Gas](https://raw.githubusercontent.com/axel80-hassos/ha-dolomiti-energia/main/docs/gas.png) |

Con il sensore **Costo luce al kWh** puoi anche ricevere una notifica quando cambia il prezzo,
ad esempio per calcolare il costo delle ricariche dell'auto elettrica:

![Notifica](https://raw.githubusercontent.com/axel80-hassos/ha-dolomiti-energia/main/docs/notifica.png)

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
