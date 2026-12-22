# Integrácia s i3

Súbor `integrations/i3/tandem.conf` pridá skratky na ovládanie Tandemu a spustí jeho živé časti.

## Pridanie do i3

Do `~/.config/i3/config` pridaj riadok:

```i3config
include ~/Projects/tandem-desktop/integrations/i3/tandem.conf
```

Ak máš projekt inde, uprav cestu podľa seba. Potom i3 znovu načítaj (`$mod+Shift+r`).

## Čo konfigurácia robí

- `$mod+Escape` — okamžite zastaví agenta (`tandem stop`)
- `$mod+Shift+Escape` — obnoví pozastavený beh (`tandem resume`); stop zruší iba `tandem reset`
- pri štarte i3 spustí monitor vstupu (`tandem live`)
- pri štarte i3 spustí overlay (`tandem overlay`)

## Zabalenie i3status

Ak používaš `i3status`, môžeš jeho výstup obaliť filtrom, ktorý pred prvý blok pridá stav Tandemu:

```i3config
bar {
    status_command i3status | tandem bar --i3status-wrap
}
```

Filtrovač prečíta JSON protokol i3status zo štandardného vstupu, pred každý riadok s blokmi doplní blok `tandem` (iba keď stav nie je `idle`) a ostatné bloky nechá bez zmeny. Ak narazí na riadok, ktorý nevie spracovať, prepošle ho nezmenený.

Bez obalenia vieš stav vypísať aj jednorazovo príkazom `tandem bar`.
