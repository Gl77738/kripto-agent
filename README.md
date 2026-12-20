# Trend agent B6: nadzorna plošča

**Stanje:** 🟢 deluje · **način:** simulacija · **platforma:** Kraken: samo javne cene. Trgovalni račun ni povezan, pravo trgovanje je v kodi onemogočeno.

## Zagoni

| | |
|---|---|
| Zadnji zagon | 20. 12. 2026 ob 05:58 (dnevna sveča 2026-12-19) |
| Naslednji zagon | 21. 12. 2026 ob 01:17 (vsak dan, GitHub lahko zamudi nekaj minut) |
| Naslednji tedenski pregled | 21. 12. 2026 ob 07:40 |
| Naslednji preizkus parametrov | 27. 12. 2026 ob 03:23 |
| Ročni zagon | [▶ Zaženi agenta](https://github.com/Gl77738/kripto-agent/actions/workflows/trend-agent.yml) → gumb *Run workflow* |

## Vrednost

| | |
|---|---|
| Začetna vrednost | **100,00 EUR** (28. 11. 2026 ob 01:46) |
| Trenutna vrednost | **100,00 EUR** |
| Donos agenta | 0,00 % |
| Kupi in drži (isti kovanci, isti dan) | -13,86 % |
| Največji padec od vrha | 0,00 % |
| V gotovini | 100,00 EUR |
| Posli / provizije | 0 / 0,00 EUR |

```mermaid
xychart-beta
    title "Kapital (EUR): agent (1. črta) in kupi in drži (2. črta)"
    x-axis ["11-27", "11-28", "11-29", "11-30", "12-01", "12-03", "12-04", "12-05", "12-06", "12-07", "12-08", "12-09", "12-10", "12-11", "12-12", "12-13", "12-14", "12-15", "12-16", "12-17", "12-18", "12-19"]
    y-axis "EUR" 77 --> 105
    line [100.00, 100.00, 100.00, 100.00, 100.00, 100.00, 100.00, 100.00, 100.00, 100.00, 100.00, 100.00, 100.00, 100.00, 100.00, 100.00, 100.00, 100.00, 100.00, 100.00, 100.00, 100.00]
    line [99.68, 98.88, 99.48, 102.48, 100.05, 94.73, 80.75, 80.33, 86.18, 83.68, 84.28, 84.97, 80.73, 84.32, 83.74, 82.96, 80.82, 79.12, 80.49, 80.28, 86.79, 86.14]
```

## Trenutno stanje kovancev

| Kovanec | Zaprtje (EUR) | SMA50 | SMA100 | SMA200 | Volatilnost | Cilj | Pozicija | Odločitev |
|---|---|---|---|---|---|---|---|---|
| BTC/EUR | 44.113,30 | ❌ -19,6 % | ❌ -30,7 % | ❌ -27,5 % | 84 % | 0 % kapitala | 0,00 EUR | v gotovini |
| ETH/EUR | 1.465,74 | ❌ -8,2 % | ❌ -23,5 % | ❌ -18,6 % | 79 % | 0 % kapitala | 0,00 EUR | v gotovini |
| SOL/EUR | 56,48 | ❌ -13,7 % | ❌ -30,3 % | ❌ -24,9 % | 84 % | 0 % kapitala | 0,00 EUR | v gotovini |

## Vsi posli (0)

Še ni poslov. Agent kupi, ko je zaprtje kovanca nad vsaj enim od drsečih povprečij.

## Zadnji tedenski pregled (Claude, 2026-12-14)

## Stanje
Kapital je 100,00 € (začetnih 100 €), donos od začetka in v tednu 0,0 %, padca od vrha ni. »Kupi in drži« je v istem obdobju na −16,26 %; agent je ves čas v gotovini.

## Kaj je agent naredil
Poslov ni bilo. Agent kupi le, ko je zaprtje nad vsaj enim od povprečij SMA 50/100/200; vsi trije kovanci so pod vsemi tremi, zato je ciljni delež povsod 0 %.

## Trg
- **BTC/EUR** (44.185,5 €): ni v trendu; pod SMA50 za 25,0 %, SMA100 za 32,5 %, SMA200 za 28,2 %. Volatilnost 84,1 % letno.
- **ETH/EUR** (1.352,84 €): ni v trendu; pod SMA50 za 20,4 %, SMA100 za 31,3 %, SMA200 za 25,4 %. Volatilnost 77,4 %.
- **SOL/EUR** (52,97 €): ni v trendu; pod SMA50 za 24,9 %, SMA100 za 36,6 %, SMA200 za 30,1 %. Volatilnost 90,9 %.

## Na kaj paziti
- Najbližje preklopu je zdaj SMA50, a je še vedno 20–25 % nad ceno; najbližje je ETH (20,4 %).
- Volatilnost je pri vseh treh zelo visoka (77–91 %), pri SOL najvišja; ob morebitnem vstopu bi bili deleži zato majhni.
- »Kupi in drži« je na −16,26 %, agent pa na 0,0 %, ker ostaja v gotovini.

Vsi pregledi: [2026-W51](reviews/2026-W51.md) · [2026-W50](reviews/2026-W50.md) · [2026-W49](reviews/2026-W49.md) · [2026-W48](reviews/2026-W48.md)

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

Zadnji preizkus: 20. 12. 2026 ob 09:21, preizkušenih 48 nastavitev na BTC/EUR, ETH/EUR od 2018-05-03; BTC/EUR, ETH/EUR, SOL/EUR od 2023-05-05.

| | Trenutno | Najboljše |
|---|---|---|
| Nastavitev | SMA 50/100/200 · volatilnost 40% · pas 25% | SMA 50/100/200 · volatilnost 40% · pas 25% |
| Sharpe (slabši od obeh obdobij) | 0,94 | 0,94 |
| Letni donos 2018– | 17,4 % | 17,4 % |
| Največji padec 2018– | -29,3 % | -29,3 % |
| Leta v plusu 2018– | 82 % | 82 % |

**Odločitev:** trenutne nastavitve ostanejo: Sharpe izboljšan le za +0.00 (potrebno +0.10).
Preizkus naprej v času: izbira najboljših nastavitev na preteklih podatkih bi bila boljša v 2 od 6 let (povprečno -4,4 odstotne točke na leto), zato se nastavitve spremenijo le ob jasni in robustni izboljšavi.

---
Posnetek 20. 12. 2026 ob 09:22. Celotna nadzorna plošča z grafom: `trend_dashboard.html` (prenesi in odpri v brskalniku).
