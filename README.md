# Trend agent B6: nadzorna plošča

**Stanje:** 🟢 deluje · **način:** simulacija · **platforma:** Kraken: samo javne cene. Trgovalni račun ni povezan, pravo trgovanje je v kodi onemogočeno.

## Zagoni

| | |
|---|---|
| Zadnji zagon | 29. 11. 2026 ob 08:26 (dnevna sveča 2026-11-28) |
| Naslednji zagon | 30. 11. 2026 ob 01:17 (vsak dan, GitHub lahko zamudi nekaj minut) |
| Naslednji tedenski pregled | 30. 11. 2026 ob 07:40 |
| Naslednji preizkus parametrov | 06. 12. 2026 ob 03:23 |
| Ročni zagon | [▶ Zaženi agenta](https://github.com/Gl77738/kripto-agent/actions/workflows/trend-agent.yml) → gumb *Run workflow* |

## Vrednost

| | |
|---|---|
| Začetna vrednost | **100,00 EUR** (28. 11. 2026 ob 01:46) |
| Trenutna vrednost | **100,00 EUR** |
| Donos agenta | 0,00 % |
| Kupi in drži (isti kovanci, isti dan) | -1,12 % |
| Največji padec od vrha | 0,00 % |
| V gotovini | 100,00 EUR |
| Posli / provizije | 0 / 0,00 EUR |

```mermaid
xychart-beta
    title "Kapital (EUR): agent (1. črta) in kupi in drži (2. črta)"
    x-axis ["11-27", "11-28"]
    y-axis "EUR" 98 --> 101
    line [100.00, 100.00]
    line [99.68, 98.88]
```

## Trenutno stanje kovancev

| Kovanec | Zaprtje (EUR) | SMA50 | SMA100 | SMA200 | Volatilnost | Cilj | Pozicija | Odločitev |
|---|---|---|---|---|---|---|---|---|
| BTC/EUR | 54.271,10 | ❌ -18,2 % | ❌ -20,6 % | ❌ -13,7 % | 45 % | 0 % kapitala | 0,00 EUR | v gotovini |
| ETH/EUR | 1.505,23 | ❌ -21,5 % | ❌ -27,3 % | ❌ -18,4 % | 64 % | 0 % kapitala | 0,00 EUR | v gotovini |
| SOL/EUR | 64,48 | ❌ -20,0 % | ❌ -26,3 % | ❌ -16,1 % | 62 % | 0 % kapitala | 0,00 EUR | v gotovini |

## Vsi posli (0)

Še ni poslov. Agent kupi, ko je zaprtje kovanca nad vsaj enim od drsečih povprečij.

## Zadnji tedenski pregled (Claude, 2026-11-28)

## Stanje
Kapital je 100,00 € (začetnih 100 €), donos od začetka 0,0 %, v tednu 0,0 %. »Kupi in drži« bi bil v istem obdobju na −0,32 %, padca od vrha ni. Vse je v gotovini.

## Kaj je agent naredil
Poslov ni bilo. Pravilo kupi le, ko je zaprtje nad vsaj enim od povprečij SMA 50/100/200; vsi trije kovanci so pod vsemi tremi, zato je ciljni delež povsod 0 %.

## Trg
- **BTC/EUR** (54.720,6 €): ni v trendu, 13,1 % pod SMA200, volatilnost 46,7 % letno.
- **ETH/EUR** (1.518,25 €): ni v trendu, 17,8 % pod SMA200, volatilnost 65,1 %.
- **SOL/EUR** (65,47 €): ni v trendu, 14,9 % pod SMA200, volatilnost 66,0 %.

## Na kaj paziti
- Prvi signal bi verjetno prišel ob preboju SMA50; oddaljenosti od SMA50 in SMA100 v podatkih ni, zato bližine preklopa ni mogoče oceniti.
- ETH in SOL imata visoko volatilnost, zato bi ob vstopu dobila manjši delež kot BTC.
- Agent ima zaenkrat le kratko zgodovino brez poslov, zato primerjava s »kupi in drži« še ne pove veliko.

Vsi pregledi: [2026-W48](reviews/2026-W48.md)

## Parametri trgovanja

| Parameter | Vrednost | Pomen |
|---|---|---|
| Kovanci | **BTC/EUR, ETH/EUR, SOL/EUR** | kovanci, s katerimi agent trguje |
| Začetni kapital (EUR) | **100** | navidezni vložek ob začetku |
| Največ na pozicijo | **20 %** | en kovanec največ ta delež kapitala |
| Drseča povprečja (dni) | **50, 100, 200** | signal = delež povprečij, nad katerimi je zaprtje |
| Ciljna volatilnost | **40 %** | manjša pozicija, ko je trg nemiren; nikoli vzvod |
| Okno volatilnosti (dni) | **30** | iz koliko dni se meri volatilnost |
| Pas za popravek velikosti | **25 %** | velikost se popravi šele ob spremembi nad tem deležem |
| Provizija na stran | **0,26 %** | Kraken taker; v simulaciji pri vsakem nakupu in prodaji |
| Zdrs na stran | **0,05 %** | slabša cena izvedbe od knjige naročil |
| Model za tedenski pregled | claude-opus-5-5 | Claude piše pregled, ne trguje |

Spremembe parametrov:

- 2026-11-28: symbols: začetek → BTC/EUR, ETH/EUR, SOL/EUR; start_capital: začetek → 100; max_position_pct: začetek → 20 %; lookbacks: začetek → 50, 100, 200; vol_target: začetek → 40 %; vol_lookback: začetek → 30; rebalance_band: začetek → 25 %; fee_per_side: začetek → 0,26 %; slippage: začetek → 0,05 %

## Izboljševanje parametrov

Zadnji preizkus: 28. 11. 2026 ob 17:29, preizkušenih 48 nastavitev na BTC/EUR, ETH/EUR od 2018-05-03; BTC/EUR, ETH/EUR, SOL/EUR od 2023-05-05.

| | Trenutno | Najboljše |
|---|---|---|
| Nastavitev | SMA 50/100/200 · volatilnost 40% · pas 25% | SMA 50/100/200 · volatilnost 40% · pas 25% |
| Sharpe (slabši od obeh obdobij) | 0,94 | 0,94 |
| Letni donos 2018– | 17,5 % | 17,5 % |
| Največji padec 2018– | -29,3 % | -29,3 % |
| Leta v plusu 2018– | 82 % | 82 % |

**Odločitev:** trenutne nastavitve ostanejo: Sharpe izboljšan le za +0.00 (potrebno +0.10).
Preizkus naprej v času: izbira najboljših nastavitev na preteklih podatkih bi bila boljša v 2 od 6 let (povprečno -4,4 odstotne točke na leto), zato se nastavitve spremenijo le ob jasni in robustni izboljšavi.

---
Posnetek 29. 11. 2026 ob 08:26. Celotna nadzorna plošča z grafom: `trend_dashboard.html` (prenesi in odpri v brskalniku).
