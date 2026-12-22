# Tandem: kontrakt modulov

Python ≥ 3.12, balík `tandem`, prostredie `uv` (`uv run pytest -q`). Závislosti: `mcp`, `i3ipc`, `python-xlib`, `pillow`; GTK3/cairo cez systémové `gi` (PyGObject), preto venv vytvárame s `--system-site-packages`. V kóde žiadne komentáre. Každý spustiteľný modul má `main(argv: list[str]) -> int` a volá sa cez `tandem <príkaz>` (`tandem/cli.py`). Konfigurácia: `tandem.config.load()` vráti dict (`config/default.toml` + `config/hosts/<p50|t495>.toml` + `~/.config/tandem/config.toml`), cesty cez `tandem.config.path(cfg, "state_dir"|"runs_dir"|"cul_bin"|"overlay_socket")`. Stav cez `tandem.state` (`load`, `update`, `stop`), režimy `idle|run|pause|stop`.

Vykonávacia vrstva pod nami: `computer-use-linux` (ďalej **cul**) v0.7.73, `cul mcp` cez stdio. Nástroje a schémy: `vendor/cul-tools.json`. Fakty z P50:
- `window_id` je X11 window id, `bounds` `{x,y,width,height}` v pixeloch plochy, `workspace` číslo i3.
- `screenshot` vráti `[image(png base64), text(json)]`, text má `coordinate_width`, `coordinate_height` (napr. 3840×1380 celá plocha), `scale`, `width`, `height`, `cropped_to_window`. Pri cieli na okno je výrez od `bounds.x, bounds.y` okna.
- Súradnice kliku `x,y` sú v capture pixeloch (`coordinate_space="capture"`), pri celej ploche = pixely plochy.
- `run_batch` má `steps: [{tool, args} | {sleep_ms}]`.
- Mutujúce nástroje majú `screenshot_after`, `include_tree`.

## 1. Dátové typy guardu (`tandem/guard.py`)
```python
@dataclass
class Window:
    id: int
    wm_class: str
    title: str
    bounds: tuple[int, int, int, int]
    visible: bool = True
    focused: bool = False
    workspace: str | None = None

@dataclass
class Context:
    windows: list[Window]
    elements: dict[tuple[int, str], dict[int, dict]] = field(default_factory=dict)
    pending_text: dict[int, str] = field(default_factory=dict)

@dataclass
class Decision:
    action: str
    reason: str = ""
    category: str | None = None
    mask: list[tuple[int, int, int, int]] = field(default_factory=list)
    target: Window | None = None

READONLY_TOOLS: set[str]
MUTATING_TOOLS: set[str]

class Guard:
    def __init__(self, guard_cfg: dict)
    def is_hidden(self, w: Window) -> bool
    def target(self, tool: str, args: dict, ctx: Context) -> Window | None
    def check(self, tool: str, args: dict, ctx: Context) -> Decision
```
`action` je `"allow"`, `"deny"` alebo `"approve"`. Gateway vedie posledný strom v `elements[(window_id, snapshot_id)]`. Hodnotou je mapa z `element_index` na `{"role": str, "name": str}`. `pending_text[window_id]` obsahuje rozpísaný text.

Pravidlá `check` (testy v `tests/test_guard.py`)

1. Zakázaný alebo neznámy nástroj dostane `deny` v kategórii `tool`. Pre `run_batch` guard kontroluje iba tvar dávky (1 až 100 krokov, bez vnorených dávok). Kroky kontroluje gateway priebežne.
2. Guard povoľuje len overiteľné argumenty daného nástroja. Zamietne napríklad `pid`, `terminal_pid`, `terminal_cwd`, `tty`, `terminal_command`, `browser_tab`, `element_identifier` aj neoveriteľné sémantické selektory elementov. Skontroluje všetky zhody každého zadaného selektora. Neznámy alebo skrytý cieľ znamená `deny`.
   - `target()` vyberie prvú zhodu v poradí `window_id`, `app_id`, `wm_class`, `title`, `window_title`, `app_name_or_bundle_identifier`. Názov triedy porovnáva bez ohľadu na veľkosť písmen, pri `app_id` akceptuje aj posledný segment a voliteľnú príponu `.desktop`. Titulok hľadá ako podreťazec.
   - Pri ukazovateľových akciách bez selektora použije okno pod bodom, inak fokusované okno. Každý zadaný bod vrátane oboch koncov ťahania kontroluje aj pri explicitnom cieli. Prekrytie rozhoduje podľa prvého viditeľného okna v poradí i3, plávajúce okná sú vyššie a pri kartách a vrstvení je viditeľná iba aktívna vetva.
   - Mutáciu bez selektora, bodu a fokusovaného okna zamietne. Pri fullscreene v i3 zostáva na danom workspace viditeľná iba vetva fullscreen kontajnera. Globálny fullscreen skryje aj okná na ostatných workspace-och.
   - Súradnice sú celočíselné pixely plochy. Explicitný `coordinate_space` mimo `desktop` a `screen`, `relative=true` alebo `scale` odlišné od 1 znamenajú `deny`. Pri `scroll` bez bodu a elementu treba cieľové okno, kontroluje sa jeho stred.
3. `is_hidden` hľadá podreťazce z `hidden_wm_classes` v triede a regulárne výrazy z `hidden_title_patterns` v titulku bez ohľadu na veľkosť písmen. Skrytý fokus blokuje aj implicitné čítanie cez `get_app_state`, `get_tree_page`, `focused_window` a `screenshot`. Celoplošná snímka s `full_screen=true` bez selektora a zoznamy zostávajú dostupné. `mask` pri čítaní a `screenshot_after` obsahuje obdĺžniky viditeľných skrytých okien.
4. Mutácie okrem `annotate` na okne s titulkom podľa `blocked_title_patterns` dostanú `deny` kategórie `social`. Neznámy index, cudzie okno alebo nezhodný snapshot znamenajú `deny` s pokynom „najprv get_app_state“.
5. Pre mutácie okrem `annotate` vyžaduje rola obsahujúca `password` súhlas kategórie `auth`. Potom sa kontrolujú `intent`, `text`, `value`, `action`, názov elementu, pri `type_text` aj spojenie rozpísaného a nového textu a pri Enteri aj rozpísaný text. Prvá zhoda z `sensitive_patterns` v poradí `send, pay, delete, auth, system` vyžaduje súhlas. Inak guard vráti `allow`.

## 2. Súhlasy (`tandem/approvals.py`, testy `tests/test_approvals.py`)
```python
def action_hash(tool: str, args: dict) -> str
class Approvals:
    def __init__(self, directory: Path, ttl_s: float = 600, now: Callable[[], float] = time.time)
    def request(self, tool: str, args: dict, reason: str, category: str | None) -> str
    def approve(self, approval_id: str) -> bool
    def consume(self, approval_id: str, tool: str, args: dict) -> bool
    def pending(self) -> list[dict]
def main(argv: list[str]) -> int
```
- `action_hash` je sha256 hex kanonického JSON (`sort_keys`, bez medzier) z `{"tool", "args"}`, kde z args sú vynechané kľúče `approval_id`, `intent`, `screenshot_after`, `include_tree`. Pri žiadosti aj spotrebe gateway zahrnie do argumentov overené `window_id` cieľa a `snapshot_id`, ak má pre toto okno aktuálny snapshot.
- `request` vytvorí 8-znakové id z `[a-z0-9]`, súbor `pending/<id>.json` s `id, hash, tool, summary, reason, category, created`. `summary` je skrátený popis akcie (max 200 znakov).
- `approve` presunie čakajúci súhlas do `approved/` iba ak nevypršal (`created + ttl_s > now()`), inak `False`.
- `consume` vráti `True` práve raz pre schválené, nevypršané id so zhodným hashom a záznam zmaže. Pri nezhode hashu vráti `False` a záznam nechá.
- CLI `tandem approve` vypíše čakajúce, `tandem approve <id>` schváli. Adresár `state_dir/approvals`.

## 3. Gateway (`tandem/gateway/`)
MCP server `tandem` (stdio), spúšťa sa `tandem gw`. Ako podproces si spustí `cul mcp` a pripojí sa k nemu ako MCP klient (`tandem/gateway/cul_client.py`).
- Ponúka všetky nástroje cul okrem `denied_tools` s pôvodnými schémami, ku každému mutujúcemu pridá voliteľné `intent: string` (krátky popis zámeru, executor ho má vyplniť) a `approval_id: string`. Navyše ponúka `i3_workspaces`, `i3_move_to_workspace`, `i3_layout`, `annotate`.
- Pred každým volaním:
  1. načíta stav `state.load`: `stop` → chyba `STOPPED: <reason>`; `pause` → čaká max `live.pause_wait_s`, potom chyba `PAUSED: <reason>`,
  2. zostaví `Context` (okná z `i3tools.visible_windows()`, elementy z posledného stromu, `pending_text`),
  3. `Guard.check`: `deny` → chyba `DENIED(<category>): <reason>`; `approve` bez platného `approval_id` → `Approvals.request` a chyba `NEEDS_APPROVAL id=<id> category=<c>: <reason>`; s platným `consume` pokračuje.
- `run_batch` vykonáva gateway pod jedným zámkom. Každý krok prechádza rovnakou kontrolou stavu, aktuálnych okien, guardu a súhlasu ako samostatný nástroj. `sleep_ms` (najviac 30 000 ms) a `delay_ms` medzi krokmi (najviac 5 000 ms) kontrolujú stav najneskôr po 50 ms spánku. Dávkový `approval_id` sa spotrebuje iba raz pri zhode hashu konkrétneho kroku.
- Pri zamietnutí, potrebe súhlasu, STOP alebo neukončenej pauze sa dávka zastaví. MCP chyba obsahuje `step` (index od nuly), `error` a `results` predchádzajúcich krokov. `stop_on_error=false` umožní pokračovať iba po chybovej odpovedi nástroja. Výsledok dávky obsahuje najviac dve posledné zamaskované snímky.
- Gateway neposiela do cul `intent`, `approval_id` ani explicitné označenie pixelov plochy. Zakazuje `screenshot_file_path`. Pri `get_app_state` a mutáciách cul s podporou `window_id` bez selektora doplní ID cieľového okna určeného guardom, ak je známe. Pri `drag` s doručením `focus` cul tento argument ignoruje. Nový strom nahradí predošlý, `get_tree_page` dopĺňa iba rovnaký snapshot. Pri práci s indexom gateway vždy posiela overené `snapshot_id`.
- Pred screenshotom pošle overlay `hide`, po ňom `show`. Na výsledný obrázok aplikuje `imaging.mask_png` s `Decision.mask` (desktop súradnice → capture súradnice podľa metadát cul).
- `list_windows`, `list_apps` aj `focused_window` odfiltrujú skryté okná a aplikácie vrátane záznamov so zhodným PID v `apps` a `accessible_apps`.
- Mutujúce: pred volaním pošle overlay `pointer` s cieľom, po volaní, ak `live.post_action_screenshot`, vráti modelu aj zamaskovaný screenshot (cez `screenshot_after` cul alebo vlastný `screenshot`).
- Po úspešnom `type_text` zostane v `pending_text` text po poslednom `\n` alebo `\r`. Úspešný `press_key` pripíše jednotlivý tlačiteľný znak, medzeru pri `Space` a veľké písmeno pri `Shift` s písmenom. `BackSpace` odstráni posledný znak. Guard pred `Enter`, `KP_Enter` alebo `Return` vrátane kombinácií skontroluje celý rozpísaný text cieľového okna. Úspešné odoslanie alebo kliknutie vymaže text iba tohto okna. Aktivácia ani zmena fokusu text nemažú. Pri obnove kontextu gateway odstráni záznamy zatvorených okien.
- Každé samostatné volanie a každý začatý krok dávky vrátane spánku zapíše `RunLog.step` (run id z env `TANDEM_RUN_ID`, inak `adhoc-<timestamp>`) a zvýši `state.step`.
- Chyby cul vracia ako MCP chybu s textom. Po zlyhaní pingu reštartuje cul ešte pred odoslaním mutácie. Po prekročení limitu 60 s reštartuje cul a vráti chybu. Odoslanú mutáciu automaticky neopakuje.

## 4. i3 (`tandem/i3tools.py`)
```python
def visible_windows() -> list[guard.Window]
def workspaces() -> list[dict]
def move_to_workspace(window_id: int, workspace: str) -> dict
def layout(window_id: int, op: str) -> dict
LAYOUT_OPS = {"splith", "splitv", "tabbed", "stacking", "toggle split", "floating toggle", "fullscreen toggle", "move left", "move right", "move up", "move down", "focus"}
```
Cez `i3ipc`. `visible_windows` vracia okná na viditeľných workspace-och (aj floating), poradie od fokusovaného/vrchného, `id` = X window id, `visible=True`; okná na neviditeľných workspace-och s `visible=False`. `layout` mimo `LAYOUT_OPS` → `ValueError`. Príkazy sa skladajú iba z overených hodnôt (žiadna injekcia do `i3-msg`): `workspace` povolený len `[\w :.-]{1,32}`.

## 5. Obrázky (`tandem/imaging.py`)
```python
def mask_png(png: bytes, rects: list[tuple[int,int,int,int]], origin: tuple[int,int], scale: float) -> bytes
def downscale_png(png: bytes, max_width: int) -> tuple[bytes, float]
```
`rects` sú v pixeloch plochy `(x, y, w, h)`; prepočet `((x - ox) * scale, (y - oy) * scale)`; vyplní čiernou, orez na rozmer obrázka.

## 6. Logy (`tandem/runlog.py`)
```python
def new_run_id() -> str
class RunLog:
    def __init__(self, runs_dir: Path, run_id: str, meta: dict | None = None)
    def step(self, tool: str, args: dict, decision: str, category: str | None, result: str, duration_ms: int, shot_before: bytes | None = None, shot_after: bytes | None = None) -> int
    def finish(self, status: str, summary: str) -> None
```
`new_run_id` = `YYYYmmdd-HHMMSS-xxxx`. Adresár `runs_dir/<run_id>/`: `meta.json` (run_id, host, started, + meta), `steps.jsonl` (jeden riadok na krok: `n, ts, tool, args, decision, category, result` (max 2000 znakov), `duration_ms`, `shot_before`, `shot_after` ako názvy súborov), PNG `0001-before.png`, `0001-after.png`, `result.json` po `finish`. Hodnoty `text` a `value` v argumentoch vrátane vnorených objektov sa vždy nahradia dĺžkou v tvare `"<redacted len=12>"`. Obrázky sa ukladajú už zamaskované.

## 7. Overlay (`tandem/live/overlay.py`, `tandem/live/overlay_client.py`)
Proces `tandem overlay`: GTK3 okná bez dekorácií typu override-redirect cez celú plochu (jedno na monitor alebo jedno cez celý root), RGBA vizuál (picom beží), prázdny input shape (klikanie prechádza), vždy navrchu. Socket `paths.overlay_socket` (unix stream, JSON riadky, každá požiadavka dostane jeden riadok odpovede `{"ok": true}` alebo `{"ok": false, "error": ...}`):
- `{"op":"hide"}` (odpovie až po odmapovaní a `XSync`), `{"op":"show"}`,
- `{"op":"pointer","x":int,"y":int,"action":"click|drag|type|key|scroll","label":str}`: kurzor agenta s plynulým presunom a vlnou pri kliku, text pre písanie,
- `{"op":"annotate","id":str,"shape":"arrow|box|circle|text","x":int,"y":int,"x2":int,"y2":int,"w":int,"h":int,"text":str,"color":"#rrggbb","ttl_ms":int}`,
- `{"op":"clear"}`,
- `{"op":"status","mode":"idle|run|pause|stop","text":str}`: pilulka v rohu a farebný rámik obrazovky (run modrá, pause žltá, stop červená, idle nič).
Súradnice v pixeloch plochy. Overlay sleduje aj `state.json` (stačí polling 200 ms) a zobrazuje status sám.
`OverlayClient(path).send(msg: dict, timeout: float = 0.3) -> bool`: nikdy nevyhodí výnimku, `False` keď overlay nebeží.

## 8. Živý režim (`tandem/live/input_monitor.py`, `tandem/live/bar.py`)
`tandem live`: XInput2 raw events (motion, button, key) z root okna cez `python-xlib`. Udalosti zo zariadení, ktorých meno obsahuje `XTEST`, ignoruje (to sú akcie agenta). Fyzický vstup pri `mode == "run"` → `state.update(mode="pause", reason="user_input")`. Ak `live.auto_resume_ms > 0` a stav je `pause` s reason `user_input` a fyzický vstup neprišiel `auto_resume_ms` → `mode="run"`. Iné pauzy neobnovuje.
`tandem bar`: i3bar/i3blocks blok. Bez argumentu vypíše jeden riadok (`▶ terra · krok 4 · Firefox`, `⏸ pauza: user_input`, `■ stop`, pri idle prázdny). `tandem bar --i3status-wrap` funguje ako filter pre `i3status` JSON protokol a predradí blok so stavom.
Integrácia `integrations/i3/tandem.conf` (súbor na `include`): `bindsym $mod+Escape exec --no-startup-id tandem stop`, `bindsym $mod+Shift+Escape exec --no-startup-id tandem resume`, `exec --no-startup-id tandem live`, `exec --no-startup-id tandem overlay`.

## 9. Vykonávateľ (`tandem/exec/`)
`tandem exec --task TEXT [--done TEXT] [--backend auto|codex|opencode|claude|local] [--effort E] [--json]`
- Vytvorí run id, nastaví `state` (`mode=run, run_id, backend, pgid=os.getpgid(0)`), spustí backend v novej skupine procesov s env `TANDEM_RUN_ID`, po skončení `mode=idle`.
- Výstup (stdout JSON pri `--json`): `{"status": "done|stuck|needs_approval|stopped|error", "summary": str, "run_id": str, "backend": str, "approval": {"id","category","reason"} | null, "actions": int, "seconds": float}`.
- Prompt vykonávateľa `tandem/exec/prompt.md`: rýchla slučka pozri → konaj → over, používaj iba nástroje `tandem`, preferuj AT-SPI selektory a klávesové skratky, vyplň `intent`, pri `NEEDS_APPROVAL`, `DENIED`, `STOPPED`, `PAUSED` dlhšie ako raz alebo po `max_failures` neúspechoch skonči. Posledný riadok odpovede je JSON `{"status","summary","approval"}`.
- Backend rozhranie (`tandem/exec/backends/<name>.py`): `def run(task: str, cfg: dict, env: dict, timeout_s: int) -> dict` vracia `{"status","summary","approval","raw"}`; `def available(cfg: dict) -> bool`.
  - `codex`: `codex exec --skip-git-repo-check --json -m <model> -c model_reasoning_effort=<effort> -c mcp_servers.tandem.command="tandem" -c mcp_servers.tandem.args=["gw"] "<prompt>"`; v env `TANDEM_RUN_ID`. Pozor: `-i` je viachodnotový, dávaj ho za prompt.
  - `opencode`: `opencode run --agent terra -m <model> --variant <variant>` (agent definovaný v `integrations/opencode/`), neskôr `opencode serve`.
  - `claude`: `claude -p --model <model> --mcp-config <tmp json> --allowedTools "mcp__tandem__*" --output-format json`.
  - `local`: OpenAI-kompatibilná slučka nad `exec.local.base_url` s nástrojmi gateway (MCP klient na `tandem gw`).
- `auto`: poradie `exec.order`, preskočí nedostupné; dostupnosť podľa `ai-usage --json` (ak existuje) a `available()`. Pri chybe kvóty („usage limit“, „rate limit“, „limit reached“) skúsi ďalší backend.

## 10. Integrácie (`integrations/`)
- `integrations/opencode/terra.md`: OpenCode agent `terra` (mode subagent, model `openai/gpt-6.1-terra#low`, nástroje iba `tandem_*`, bez bash/edit/write), `integrations/opencode/mcp.json`: úryvok `mcp.tandem` pre `opencode.json`.
- `integrations/claude/mcp.json`: MCP config pre Claude Code.
- `integrations/skill/SKILL.md`: skill `tandem` pre plánovačov (Opus/Astra): ako rozložiť úlohu, volať `tandem exec --json` alebo subagenta `terra`, ako riešiť `needs_approval` (opýtať sa používateľa, po súhlase spustiť `tandem approve <id>` a zopakovať krok), zákaz sociálnych sietí.
- `scripts/install.sh`: stiahne cul podľa `vendor.lock` do `cul_bin`, overí sha256, vytvorí `uv venv --system-site-packages`, nainštaluje balík. Nič nekopíruje do konfigov používateľa, iba vypíše, čo pridať.

## 11. Prehrávanie a benchmark
- `tandem replay [run_id] [--out file.html]`: bez id zoznam behov, s id statické HTML (kroky, rozhodnutia, časy, obrázky pred/po vložené relatívne) v `runs_dir/<id>/replay.html`.
- `bench/tasks.toml` + `bench/run.py` (`tandem bench [--backend B] [--task id]`): spustí `tandem exec --json` na úlohách, z `steps.jsonl` spočíta počet akcií, medián a p90 latencie akcie, celkový čas a úspešnosť, zapíše `bench/results/<date>-<host>.md`. Overenie úspechu je per úloha príkaz (`check = "..."`), napr. `i3-msg -t get_tree | jq …`.
