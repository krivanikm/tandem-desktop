---
name: tandem
description: Ovládanie desktopu cez Tandem (plánovač Opus/Astra, vykonávateľ Terra cez MCP tandem). Použi pri úlohách, ktoré treba spraviť na obrazovke v X11/i3.
---

# Tandem

Použi tento skill na prácu v grafickom prostredí X11/i3, napríklad na presun okna, vyplnenie formulára alebo prečítanie údajov z aplikácie.

## Rozloženie úlohy

1. Over alebo doplň kontext, potom rozdeľ úlohu na malé podúlohy, ktoré Terra zvládne v jednej relácii.
2. Pre každú podúlohu uveď v `task` cieľ a aplikáciu alebo okno. Do `done` napíš pozorovateľný stav, ktorý potvrdí splnenie úlohy.
3. Ďalšiu podúlohu spusti po tom, čo predchádzajúca vráti `done`.

## Spustenie vykonávateľa

```bash
tandem exec --json --task "Presuň okno Firefoxu na pracovnú plochu 2" --done "Zoznam okien priraďuje Firefox k pracovnej ploche 2"
```

`tandem exec --json` vráti JSON so `status`, `summary`, `run_id`, `backend`, `approval`, `actions` a `seconds`. Voliteľne použi `--backend auto|codex|opencode|claude|local` a `--effort low|medium|high|xhigh`.

V OpenCode môžeš namiesto shellu použiť subagenta `terra` s rovnakým zadaním a kritériom hotovo.

## Spracovanie statusov

- Pri `done` pokračuj ďalšou podúlohou alebo skonči.
- Pri `stuck` použi `summary` na zistenie prekážky. Skús iný postup, ak to stav umožňuje.
- Pri `needs_approval` sa **vždy opýtaj používateľa na konkrétnu akciu**. Popíš cieľ a dôsledok, napríklad príjemcu a text správy alebo položku, ktorá sa má vymazať. Až po výslovnom súhlase spusti `tandem approve <id>`. Ak príkaz uspeje, zopakuj krok a odovzdaj vykonávateľovi `approval.id`, aby ho poslal ako `approval_id` pri tej istej akcii s rovnakými argumentmi. Pri odmietnutí krok vynechaj. Ak súhlas vypršal, nový identifikátor schváľ až po novom súhlase používateľa.
- Pri `stopped` ukonči vykonávanie a oznám používateľovi stav.
- Pri `error` použi `summary` na zistenie príčiny. Ak ju vieš odstrániť, pred zopakovaním over stav plochy.

## Bezpečnosť

- Sociálne siete (Instagram, Facebook, TikTok, X/Twitter, Threads) cez Tandem neautomatizuj vôbec, ani na čítanie či po prihlásení.
- Neprihlasuj sa do viacerých účtov tej istej služby ani nevytváraj ďalšie účty.
- Okná správcov hesiel a prihlasovacie dialógy nechaj na používateľa.
- Pred prácou môžeš skontrolovať stav cez `tandem status`.

## Kill switch

Skratka i3 `$mod+Escape` spustí `tandem stop`. Stop je konečný, `tandem resume` ho nezruší. Pozastavený beh obnoví skratka `$mod+Shift+Escape` (`tandem resume`). Po stope sa stav vynuluje cez `tandem reset` a úloha sa spustí znova.
