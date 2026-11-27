# Največja tveganja tega agenta

Razvrščeno od najpomembnejšega. Številke veljajo za privzete nastavitve (`config.yaml`: 500 EUR, Kraken taker 0,26 %,
zdrs 0,05 %, `claude-opus-5-5`) in za backtest zadnjih 90 dni (30. 8. – 27. 11. 2026).

## 1. Strategija nima dokazane prednosti

- V 90-dnevnem backtestu je agent naredil **1 posel** (+0,03 %). To ni dokaz, da strategija deluje, ampak da
  večinoma ne trguje. V istem obdobju so BTC, ETH in SOL padli za 19–28 %, zato je mirovanje izgledalo dobro.
- Ko pravila omilimo, je rezultat negativen:

  | Različica | Posli | Donos | Delež zmag | Profit factor |
  |---|---|---|---|---|
  | privzeto (`cost_multiple 3`) | 1 | +0,03 % | – | – |
  | `cost_multiple 1.5` | 39 | −8,0 % (sprožen kill switch) | 21 % | 0,09 |
  | maker 0,16 % + `cost_multiple 2` | 55 | −5,7 % | 35 % | 0,29 |

- 90 dni je kratko obdobje z enim samim režimom trga (padanje). V bikovskem trgu se bo agent obnašal drugače
  in tega backtest ne pokaže.
- Javni rezultati podpirajo previdnost: v Alpha Areni sta bila v plusu le 2 od 6 LLM-jev, v produkcijski študiji
  je bilo neto pozitivnih le 15 % LLM agentov.

## 2. Provizije borze so večje od Claudovega stroška in pojedo večino prednosti

To je največji posamezni strošek. Primer posla pri ATR 0,75 % (najmanj, kar filter okolja dovoli):

- Velikost pozicije: tveganje 0,5 % od 500 EUR = 2,50 EUR bi dalo ~222 EUR pozicije, a omejitev 30 % kapitala
  jo zmanjša na **150 EUR**.
- Stroški celotnega posla (nakup + prodaja, provizija + zdrs): 0,62 % × 150 EUR = **~0,93 EUR**.
- Izguba ob stopu (1,5 ATR): 1,69 EUR + 0,93 EUR stroškov = **~2,62 EUR**.
- Dobiček ob cilju (2,5 ATR): 2,81 EUR − 0,93 EUR stroškov = **~1,88 EUR**.
- **Prag rentabilnosti je ~58 % dobičkonosnih poslov.** Omiljene različice v backtestu so dosegle 21–35 %.

Kaj pomaga: nižja provizija (maker naročila, višja stopnja prometa na borzi), redkejši posli, večji cilji.
Kaj ne pomaga: več poslov.

## 3. Strošek Clauda

Claude se kliče **samo ob veljavnem signalu**, zato je strošek odvisen od tega, kako pogosto je okolje primerno.

| | Ocena |
|---|---|
| Vhod na klic (posnetek trga + sistemski prompt + orodje) | ~1.500–2.000 žetonov |
| Izhod na klic (razmišljanje pri `effort: low` + odločitev) | ~300–1.000 žetonov |
| Cena na klic, `claude-opus-5-5` ($4 / $20 na milijon) | **~0,013–0,027 USD** |
| Največ na dan (limit 40 klicev) | ~0,50–1,10 USD |
| Največ v 7-dnevnem testu | ~4–8 USD |
| Največ na mesec | ~16–32 USD |
| Realno pri trenutnem trgu (okolje primerno < 1 % časa) | nekaj centov na teden |

- Na posel je Claude poceni (~0,02 EUR proti ~0,93 EUR provizij borze). Drag postane, če pravila omilimo in
  signalov je veliko, ali če ga kličemo v vsakem ciklu (koda tega ne počne).
- Cenejše možnosti: `claude-sonnet-5-5` ($2 / $10) je približno pol cenejši, `claude-haiku-5-5` ($0,10 / $0,50)
  pa približno 30-krat. Ali cenejši model filtrira enako dobro, pokaže le primerjava v paper tradingu.
- Ocena cene vsakega klica se zapiše v bazo (`llm_calls`). Na nadzorni plošči in v poročilu jo vidiš sproti.
- **Claude doda vrednost samo, če izboljša rezultat glede na isto strategijo brez njega.** To preveriš tako,
  da vzporedno poženeš kontrolno skupino z `llm.enabled: false`. Če razlike ni, ga izklopi.

## 4. Tveganja samega Claude filtra

- **Nedeterminističnost:** isti vhod lahko da različno odločitev. Rezultata enega tedna ni mogoče ponoviti.
- **Zavrne dobre ali odobri slabe posle:** filter lahko odreže ravno redke dobre posle. Ker posli niso pogosti,
  bo za zanesljivo oceno potrebnih več mesecev.
- **Menjava ali upokojitev modela:** nov model se lahko obnaša drugače. Po vsaki menjavi znova poženi paper test.
- **Izpad API-ja, timeout (20 s) ali zavrnitev modela:** agent posla ne odpre. To je varno, a zamudi priložnosti.
- **Zakasnitev:** klic traja nekaj sekund; cena se medtem lahko premakne. Vstop se izvede po ceni ob signalu.
- Claude ne more spremeniti stopa, cilja, velikosti ali odpreti posla. To omejuje škodo, ki jo lahko naredi.

## 5. Simulacija je bolj optimistična od resničnosti

- Stop se izvrši točno po ceni stopa (ali po odprtju sveče ob gapu). V živo je zdrs ob hitrem padcu večji.
- Ni delnih polnitev, zavrnjenih naročil ali čakalnih vrst na borzi.
- Izhodi se preverjajo enkrat na minuto, med cikloma lahko cena preskoči več ravni.
- Backtest uporablja sveče z **Bitstampa**, simulacija v živo pa cene s **Krakna**. Razlike so majhne, a obstajajo.
- Backtest nima knjige naročil, zato filtra spreada in globine v njem ne delujeta.

## 6. Tehnična tveganja

- **Izpad strežnika ali omrežja:** agent med izpadom ne preverja stopov. Po ponovnem zagonu nadaljuje iz baze,
  a zamujenih izhodov ne izvede za nazaj po pravih cenah.
- **Izpad ali omejitve API-ja Krakna:** napaka pri enem simbolu ne ustavi zanke, cikel za ta simbol pa se preskoči.
- **Napačna ura strežnika:** povzroči napačno določanje zaprtih sveč. Na VPS vklopi NTP.
- **Disk in baza:** SQLite je zanesljiv, a datoteko `paper.db` občasno kopiraj.

## 7. Varnost

- `ANTHROPIC_API_KEY` je samo v `.env`, ki je v `.gitignore`. Datoteke `.env` nikoli ne pošiljaj ali commitaj.
  V konzoli Anthropic nastavi **mesečni limit porabe**, da napaka ne more povzročiti velikega računa.
- Nadzorna plošča posluša samo na `127.0.0.1`. Če `host` spremeniš na `0.0.0.0`, jo vidi vsak na internetu,
  ker nima gesla. Uporabi SSH tunel.
- `stanje.html` vsebuje vse tvoje posle. Ne objavljaj je javno.

## 8. Ob morebitnem prehodu v živo (zdaj onemogočeno)

- `LiveExecutor` namenoma ne deluje. Pravo trgovanje zahteva stop-loss naročila na borzi, usklajevanje stanja
  ob zagonu, preverjanje najmanjših naročil in natančnosti cen ter postopno povečevanje kapitala.
- Davki: pri FURS preveri obdavčitev kripto dobičkov. Borze v EU od 2026 po DAC8 poročajo posle davčnim organom.
- Vedenjsko tveganje: povečevanje kapitala po nekaj dobrih dneh je najpogostejši vzrok velikih izgub.
- Trguj samo z zneskom, ki si ga lahko privoščiš izgubiti. Dobička ne zagotavlja nič.
