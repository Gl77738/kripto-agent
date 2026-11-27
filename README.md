# Kripto agent (simulacija) s Claude filtrom tveganja

Simulacijski (paper) trgovalni agent za kratkoročno trgovanje na spot trgu (BTC/EUR, ETH/EUR, SOL/EUR).
Trguje na **pravih cenah v realnem času, a samo z navideznim denarjem**. Pravo trgovanje je onemogočeno:
`LiveExecutor` ob vsakem klicu sproži `NotImplementedError`.

Opozorilo: dobička ne zagotavlja nič. To je tehnični projekt, ne naložbeni nasvet.

## Načela

1. Vstopni signal pride samo iz determinističnih pravil v kodi (`strategy.py`).
2. Claude signal lahko le odobri, zmanjša ali zavrne. Nikoli ne odpre posla in ne določa stopa, cilja ali količine.
3. Izhodi (stop, cilj, breakeven, časovni izhod, zaprtje pod EMA50) gredo mimo Clauda.
4. Vse omejitve tveganja so v `config.yaml` in `risk.py`, ne v promptu.
5. Claude se kliče samo ob veljavnem signalu, največ 40-krat na dan.
6. Ob kakršnikoli napaki pri klicu Clauda se posel ne odpre.
7. Samo dolge pozicije, brez vzvoda.

## Struktura

| Datoteka | Naloga |
|---|---|
| `config.yaml` | vse nastavitve in omejitve tveganja |
| `data.py` | javni podatki z borze (samo zaprte sveče, knjiga naročil) |
| `features.py` | indikatorji (EMA, RSI, ATR, MACD, percentil volatilnosti …) |
| `environment.py` | ali je okolje primerno za nove vstope |
| `strategy.py` | vstopno pravilo »pullback v trendu« in izhodna pravila |
| `risk.py` | omejitve tveganja in velikost pozicije |
| `llm_filter.py`, `prompts/filter_system.txt` | Claude filter (approve / reduce / reject) |
| `agent.py` | skupni odločevalni cikel za simulacijo in backtest |
| `paper_executor.py` | simulirana izvedba (zdrs, provizije, gap pri stopu) |
| `journal.py` | SQLite dnevnik vseh poslov, signalov, okolja, klicev Clauda in napak |
| `run_paper.py` | 7-dnevni test v živo |
| `report.py` | poročilo `report.md` in `trades.csv` |
| `backtest.py` | backtest zadnjih 90 dni brez Clauda |
| `dashboard.py`, `static/dashboard.html` | okno za spremljanje rezultatov v brskalniku |
| `tests/` | enotni testi (pytest) |

## Namestitev

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env      # vpiši ANTHROPIC_API_KEY
```

API ključ borze ni potreben, ker agent bere samo javne cene. Teste poženeš s `pytest`.

## Backtest

```bash
python backtest.py
```

Zgodovinske 15m sveče prenese z Bitstampa (`history_exchange`), ker Kraken vrne samo zadnjih 720 sveč.
Uporablja iste funkcije kot simulacija, brez Clauda, s provizijami in zdrsom. Izpiše metrike in primerjavo
s »kupi in drži« ter zapiše `backtest_report.md`, `backtest_trades.csv` in `backtest.db`.

## 7-dnevni test v tmux

```bash
tmux new -s agent
source .venv/bin/activate
python run_paper.py
```

Odklop: `Ctrl+B`, nato `D`. Ponovni priklop: `tmux attach -t agent`.
Test se po izpadu ali ponovnem zagonu nadaljuje iz `paper.db`. Po 7 dneh agent zapre odprte pozicije
z razlogom »konec testa«.

Za kontrolno skupino brez Clauda nastavi `llm.enabled: false` (in drug `db_path`) ter poženi drugi proces.

## Okno za spremljanje

```bash
python dashboard.py                    # odpri http://127.0.0.1:8050
python dashboard.py --db backtest.db   # ogled backtesta
```

Prikaže stanje agenta (teče ali ne, napredek testa), kapital, donos, posle, profit factor, drawdown,
graf kapitala, rezultat po poslih, trenutno oceno okolja za vsak simbol z razlogi, odprte pozicije,
zaprte posle, vse signale (tudi zavrnjene), odločitve Clauda s ceno klicev in napake.
Osvežuje se vsakih 30 sekund. Bazo odpre samo za branje in ne more trgovati.

Na VPS-ju pusti `host: 127.0.0.1` in okno odpri prek SSH tunela:

```bash
ssh -L 8050:127.0.0.1:8050 uporabnik@streznik
```

nato v brskalniku odpri http://localhost:8050.

### Brez Pythona na svojem računalniku

Agent sam potrebuje Python tam, kjer teče (na VPS-ju z Linuxom je Python že nameščen). Za ogled rezultatov
pa ga ne potrebuješ:

- Agent vsakih 15 minut osveži datoteko **`stanje.html`** (nastavitev `dashboard.snapshot`). To je ista
  nadzorna plošča v eni datoteki s podatki v njej. Prenesi jo na svoj računalnik ali telefon in jo odpri
  z dvoklikom v kateremkoli brskalniku. Ne osvežuje se sama: za novejše stanje jo prenesi znova.
  Prenos z VPS-ja: `scp uporabnik@streznik:kripto-agent/stanje.html .` (ali WinSCP / FileZilla).
- Ročno jo ustvariš z `python dashboard.py --export stanje.html` (na strežniku).
- Za sprotno osveževanje uporabi SSH tunel iz prejšnjega razdelka; `ssh` je že vgrajen v Windows 10/11 in macOS.

## Vmesno in končno poročilo

```bash
python report.py
```

Kadarkoli med testom ali po njem. Zapiše `report.md` (povzetek, posli po dnevih, tabela vseh poslov,
neizvedeni signali) in `trades.csv`. Časi so v Europe/Ljubljana.

## Kako ustaviti agenta

- `Ctrl+C` v oknu tmux: varna ustavitev brez izgube podatkov.
- Datoteka `STOP` v mapi projekta (`touch STOP`): agent ne odpira novih poslov, odprte pa še upravlja.
- Ob največjem drawdownu (8 %) agent sam zapre pozicije, ustvari `STOP` in se ustavi. Ponovni zagon je ročen:
  izbriši `STOP` in znova poženi.

## Odstopanja od specifikacije

- **Pogoj ATR v filtru okolja.** Specifikacija zahteva `ATR% ≥ cost_multiple × stroški` (3 × 0,62 % = 1,86 %),
  hkrati pa `ATR% ≤ max_atr_pct` (1,5 %). Pogoja se izključujeta, zato bi bilo okolje vedno neprimerno.
  Uporabljen je enak test kot pri vstopu: `target_atr × ATR% ≥ cost_multiple × stroški` (ATR ≥ ~0,74 %).
- **Percentil volatilnosti na 15m** se računa na 7 dneh namesto 30, ker Kraken vrne samo ~7,5 dneva 15m sveč.
  Enako okno uporablja backtest. Za 1h in 4h je okno 30 dni.
- **Claude API.** Trenutni modeli ne sprejmejo vsiljenega `tool_choice`, zato je orodje `submit_decision`
  ponujeno s `tool_choice: auto` in strogo shemo, prompt pa zahteva odgovor samo z orodjem. Če klica orodja ni,
  je odločitev `reject`. Vklopljen je strežniški fallback ob zavrnitvi modela (refusal); tudi zavrnitev pomeni `reject`.
- **Backtest** nima knjige naročil, zato filtra spreada in globine v njem nista uporabljena.

## Omejitve simulacije

- Stop in cilj se izvršita po svoji ceni (pri gapu po ceni odprtja). V resnici je zdrs pri stopu lahko večji.
- Sveča 1m, v kateri pride do vstopa, vsebuje tudi nekaj sekund pred vstopom.
- Ocena cene klicev Clauda je v USD po ceniku iz `config.yaml`.
