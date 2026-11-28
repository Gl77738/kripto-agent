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
| `backtest.py` | backtest zadnjih 365 dni brez Clauda, po četrtletjih |
| `trend_agent.py`, `static/trend_dashboard.html` | trend agent B6: dnevni zagon, poročilo, tedenski pregledi Clauda |
| `.github/workflows/trend-agent.yml` | samodejni dnevni zagon B6 na GitHubu |
| `optimize.py`, `.github/workflows/trend-optimize.yml` | tedenski preizkus parametrov B6, predlog prek pull requesta |
| `trend_daily.py` | sledenje trendu na dnevnih svečah (dolgo/gotovina ali dolgo/kratko) proti kupi in drži |
| `compare.py` | dva agenta na isti zgodovini (trenutne proti spremenjenim nastavitvam) |
| `settings.py`, `static/settings.html` | stran z nastavitvami: meje, zapis v `config.yaml`, zgodovina |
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

## Validacija nastavitev: 1 leto in dva agenta

Nastavitve preverjaš na zadnjem letu zgodovine, ne s 7-dnevnim testom (7 dni da 0–5 poslov).

```bash
python backtest.py
```

Backtest zadnjih 365 dni (15m sveče z Bitstampa, ker Kraken vrne samo zadnjih 720 sveč). Uporablja iste funkcije
kot simulacija, brez Clauda, s provizijami in zdrsom. Izpiše metrike, primerjavo s »kupi in drži« in rezultat
**po četrtletjih** ter zapiše `backtest_report.md`, `backtest_trades.csv` in `backtest.db`.

```bash
python compare.py --set risk.fee_per_side=0.0016
```

Dva agenta na isti zgodovini: A = trenutni `config.yaml`, B = ena spremenjena nastavitev. Tečeta vzporedno,
izpis pokaže oba drug ob drugem, skupaj in po četrtletjih. Isto naredi gumb »Preizkusi na zgodovini« na strani
z nastavitvami. Pravila:

1. Hkrati spremeni samo eno nastavitev.
2. Sprememba je dobra samo, če B izboljša večino četrtletij, ne le skupnega rezultata.
3. Ne optimiziraj več kot 3–4 nastavitev, sicer se prilagodiš šumu.
4. Šele nato 7-dnevni test v živo, z vzporednima procesoma B (brez Clauda) in C (s Claudom).

Za spremembo samo pri enem zagonu backtesta: `python backtest.py --set strategy.target_atr=3.5`.

## Sledenje trendu na dnevnih svečah (`trend_daily.py`)

Druga strategija, ločena od 15m agenta: za vsak kovanec enkrat na dan, po dnevnem zaprtju,
`close > SMA(100)` pomeni dolgo pozicijo, sicer gotovino (ali kratko pozicijo v različici dolgo/kratko).
Velikost se lahko prilagaja volatilnosti (cilj 40 % letno, nikoli vzvod). Izvedba ob odprtju naslednjega dne,
s provizijami, zdrsom in pri kratkih pozicijah z dnevnim stroškom izposoje.

```bash
python trend_daily.py
```

```bash
python trend_daily.py --symbols BTC/EUR ETH/EUR SOL/EUR
```

Izpiše primerjavo s »kupi in drži«, rezultat po letih, vzvod 1x/2x/3x (z izposojo in likvidacijo) in
robustnost (SMA 50/100/150/200). Stolpec »leta v plusu« je delež vseh 365-dnevnih obdobij s pozitivnim donosom.
Vzvod se simulira na ravni računa: če najslabše dnevne cene potisnejo kapital pod 40 % uporabljene marže,
se vse pozicije likvidirajo s provizijo 2 %. Strošek izposoje (privzeto 0,06 % na dan) je predpostavka;
preveri dejanske pogoje na borzi.
Dnevne sveče z Bitstampa: BTC od 2016, ETH od 2017, SOL od 2022.

## Trend agent B6 (`trend_agent.py`): en zagon na dan

Aktivni agent za sledenje trendu: vsak dan po dnevnem zaprtju (00:00 UTC) za BTC, ETH in SOL izračuna,
nad koliko od povprečij SMA 50/100/200 je cena, prilagodi velikost volatilnosti in ob spremembi kupi ali proda
(simulacija na pravih cenah Krakna). Začetni kapital 100 €, ena pozicija največ 1/5 kapitala (20 €).
Claude enkrat na teden (ponedeljek) napiše kratek pregled; poslov ne odpira in pravil ne spreminja.

```bash
python trend_agent.py
```

Zapiše `trend_state/TREND_REPORT.md` (trenutno stanje), `trend_state/trend_dashboard.html` (nadzorna plošča),
`trend_state/reviews/<leto>-W<teden>.md` (tedenski pregledi) in `trend_state/trend.db`. Ponovni zagon istega
dne ne naredi ničesar.

### Brez strežnika: GitHub Actions

Datoteka `.github/workflows/trend-agent.yml` požene agenta vsak dan ob 00:17 UTC na GitHubu (za zasebne
repozitorije brezplačno do 2.000 minut na mesec, en zagon traja 1–2 minuti). Stanje se shrani v vejo
`trend-state`.

1. Tedenske preglede piše načrtovano opravilo v Claude Code (v okviru naročnine na Claude, brez API ključa):
   vsak ponedeljek prebere stanje z `python trend_agent.py --state-dir state --review-input`, napiše pregled
   in ga shrani s `--save-review`. Namesto tega lahko dodaš skrivnost `ANTHROPIC_API_KEY`
   (Settings → Secrets and variables → Actions); takrat pregled napiše agent sam prek API-ja.
2. Prvi zagon takoj: **Actions → Trend agent B6 → Run workflow** (možnost »Napiši Claudov pregled zdaj«).
3. **Na telefonu** (aplikacija GitHub ali brskalnik): odpri repozitorij, preklopi na vejo `trend-state`.
   `README.md` je trenutno stanje, mapa `reviews/` so tedenski pregledi.
   Nadzorno ploščo `trend_dashboard.html` prenesi in odpri v brskalniku.
4. Če zagon ne uspe, GitHub pošlje e-pošto.

**Nadzorna plošča** je `README.md` na veji `trend-state` (na telefonu se prikaže kot stran): stanje in povezava
s platformo, zadnji in naslednji zagon z gumbom za ročni zagon, začetna in trenutna vrednost z grafom, stanje
kovancev, vsi posli, vsi parametri z zgodovino sprememb, zadnji tedenski pregled in rezultat preizkusa parametrov.

### Izboljševanje parametrov (`optimize.py`)

Vsako nedeljo (`.github/workflows/trend-optimize.yml`) se na dveh zgodovinah (BTC + ETH od 2018 in vsi kovanci
od 2023) preizkusi 48 nastavitev (drseča povprečja × ciljna volatilnost × pas za popravek). Predlog nastane le,
če je najboljša nastavitev robustno boljša: Sharpe višji vsaj za 0,10 na obeh zgodovinah, enako ali več
dobičkonosnih let, največji padec ne več kot 3 odstotne točke slabši in boljša je tudi večina sosednjih nastavitev.
Takrat se odpre pull request; sprememba velja šele, ko ga potrdiš (Merge). Kovanci, stroški in pravilo največ
1/5 kapitala na pozicijo se nikoli ne spreminjajo. Za samodejno odpiranje zahtevkov vklopi
**Settings → Actions → General → Workflow permissions → Allow GitHub Actions to create and approve pull requests**.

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

### Nastavitve

Na http://127.0.0.1:8050/nastavitve (gumb »Nastavitve« na nadzorni plošči) vidiš ključne nastavitve agenta
z opisom, dovoljenim obsegom in privzeto vrednostjo ter jih spreminjaš:

- vsaka vrednost ima trde meje (npr. tveganje na posel največ 2 %, pozicija največ 100 % kapitala, brez vzvoda);
- sprememba, ki poveča tveganje, je označena z opozorilom, shranjevanje zahteva potrditev;
- desno se sproti izračuna, kaj osnutek pomeni: stroški posla, najmanjši ATR za vstop, prag rentabilnosti,
  velikost pozicije, izguba ob stopu, dobiček ob cilju in cena klica Clauda;
- »Preizkusi na zgodovini (1 leto)« požene primerjavo dveh agentov (shranjeno proti osnutku), ne da bi kaj shranil;
- shranjene spremembe gredo v `config.yaml` (prejšnja različica v `config.yaml.bak`, zgodovina v
  `config_changes.jsonl`); agent, ki teče, jih začne uporabljati v eni minuti, sprememba se zapiše v njegovo bazo;
- »Privzete vrednosti« naloži vrednosti iz `config.defaults.yaml`.

Spreminjanje med 7-dnevnim testom pomeša rezultate. Če nastavitev spremeniš, začni nov test (nov `db_path`).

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
