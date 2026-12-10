"""Monitor de eventos em site: vigia vagas de eventos e se inscreve quando abrem.

Detecção: API interna `next-api/competition/future-list` do site configurado (busca por nome + período),
campo eventSlotsAvailability.availableSlots > 0. Inscrição: automação da tela
(Ver Evento -> Me Cadastrar), confirmada depois pela API (userSignedToCompetition).

Uso:
  python monitor.py --dry-run       # uma checagem; avisa mas NÃO se inscreve
  python monitor.py --once          # uma checagem completa
  python monitor.py                 # loop de run_seconds (modo GitHub Actions)
  python monitor.py --test-notify   # push de teste

Env: NTFY_TOPIC, SESSION_STATE_FILE, EVENT_NAME, EVENTS_URL, AUTO_REGISTER (sobrescrevem o config.json)
"""
import argparse
import json
import os
import sys
import time
import unicodedata
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import Error as PWError
from playwright.sync_api import sync_playwright

HERE = Path(__file__).parent
STATE_FILE = HERE / "state.json"
ART_DIR = HERE / "artifacts"


class SessionExpired(Exception):
    pass


def log(msg: str) -> None:
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)


def norm(s: str) -> str:
    s = unicodedata.normalize("NFD", s or "")
    return " ".join("".join(c for c in s if unicodedata.category(c) != "Mn").lower().split())


def load_config() -> dict:
    cfg = json.loads((HERE / "config.json").read_text(encoding="utf-8"))
    cfg["events_url"] = os.environ.get("EVENTS_URL") or cfg["events_url"]
    default_auto = cfg.get("auto_register", True)
    if os.environ.get("AUTO_REGISTER"):
        default_auto = os.environ["AUTO_REGISTER"].lower() in ("1", "true", "yes")
    # lista de eventos: strings ou {"name": ..., "auto_register": ...}; EVENT_NAME (separado por ';') sobrescreve
    raw = cfg.get("events") or ([cfg["event_name"]] if cfg.get("event_name") else [])
    if os.environ.get("EVENT_NAME"):
        raw = [n.strip() for n in os.environ["EVENT_NAME"].split(";") if n.strip()]
    cfg["events"] = [
        {"name": e, "auto_register": default_auto} if isinstance(e, str)
        else {"name": e["name"], "auto_register": e.get("auto_register", default_auto)}
        for e in raw
    ]
    if not cfg["events"]:
        sys.exit("Nenhum evento em config.json (campo 'events').")
    cfg.setdefault("search_days_ahead", 800)
    return cfg


def load_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_state(state: dict) -> None:
    STATE_FILE.write_text(json.dumps(state), encoding="utf-8")


def notify(title: str, message: str, priority: str = "high", click: str | None = None) -> None:
    topic = os.environ.get("NTFY_TOPIC")
    if not topic:
        log(f"(sem NTFY_TOPIC) {title}: {message}")
        return
    headers = {"Title": title.encode("ascii", "ignore").decode(), "Priority": priority}
    if click:
        headers["Click"] = click
    req = urllib.request.Request(
        f"https://ntfy.sh/{topic}", data=message.encode("utf-8"), headers=headers, method="POST"
    )
    try:
        urllib.request.urlopen(req, timeout=15).read()
    except Exception as e:  # aviso nunca derruba o monitor
        log(f"falha ao enviar ntfy: {e}")


def snap(page, name: str) -> None:
    ART_DIR.mkdir(exist_ok=True)
    try:
        page.screenshot(path=str(ART_DIR / f"{name}.png"), full_page=True)
    except Exception:
        pass


def api_url(cfg: dict) -> str:
    u = urlparse(cfg["events_url"])
    return f"{u.scheme}://{u.netloc}/next-api/competition/future-list"


def date_params(cfg: dict) -> dict:
    today = datetime.now()
    end = today + timedelta(days=cfg["search_days_ahead"])
    return {
        "CompetitionSearch[future_list_date_from]": today.strftime("%d/%m/%Y"),
        "CompetitionSearch[future_list_date_to]": end.strftime("%d/%m/%Y"),
    }


def fetch_event(ctx, cfg: dict, name: str) -> dict | None:
    """Busca o evento pela API. Levanta SessionExpired se a sessão caiu."""
    params = {"CompetitionSearch[name]": name, **date_params(cfg)}
    r = ctx.request.get(api_url(cfg), params=params)
    try:
        data = r.json()
        items = data["items"]
    except Exception:
        raise SessionExpired(f"resposta inesperada da API (HTTP {r.status})")
    want = norm(name)
    matches = [i for i in items if want in norm(i["name"])]
    if len(matches) > 1:  # prefere o nome exato
        exact = [i for i in matches if norm(i["name"]) == want]
        matches = exact or matches
    return matches[0] if matches else None


def slots_of(ev: dict) -> int:
    """Vagas disponíveis. availableSlots=null (sem limite, 'Vagas: Livre') conta como aberto."""
    a = ev.get("eventSlotsAvailability")
    if not a:  # sem controle de vagas informado pelo site: trata como aberto
        return 999
    n = a.get("availableSlots")
    if n is None:
        return 0 if a.get("isEligible") is False else 999
    return int(n)


def register_via_ui(ctx, cfg: dict, ev: dict, name: str) -> None:
    """Abre a lista, filtra pelo nome, clica 'Ver Evento' e 'Me Cadastrar'."""
    page = ctx.new_page()
    extra = date_params(cfg)

    def add_dates(route):  # a tela só pede até o fim do mês; ampliamos o período
        url = route.request.url
        sep = "&" if "?" in url else "?"
        qs = "&".join(f"{k.replace('[', '%5B').replace(']', '%5D')}={v.replace('/', '%2F')}" for k, v in extra.items())
        if "future_list_date_from" in url:
            return route.continue_()
        route.continue_(url=f"{url}{sep}{qs}")

    page.route("**/next-api/competition/future-list*", add_dates)
    try:
        page.goto(cfg["events_url"], wait_until="networkidle", timeout=45000)
        close = page.get_by_role("button", name="Fechar")
        if close.count():
            close.first.click()
        box = page.get_by_placeholder("Filtrar por nome do evento...")
        box.click()
        box.fill(name)
        page.wait_for_timeout(2500)
        card = page.locator("div").filter(has_text=ev["name"]).filter(
            has=page.get_by_text(cfg["view_button_text"], exact=False)
        ).last
        card.get_by_text(cfg["view_button_text"], exact=False).first.click()
        page.get_by_role("button", name=cfg["register_button_text"]).first.click(timeout=15000)
        page.wait_for_timeout(1500)
        # diálogo "Termos de cadastro": marcar "Estou ciente" e confirmar no próprio diálogo
        dlg = page.get_by_role("dialog").filter(has_text="Termos de cadastro")
        if dlg.count():
            ciente = dlg.get_by_label("Estou ciente")
            if ciente.count():
                ciente.first.check()
            else:
                dlg.get_by_text("Estou ciente").first.click()
            page.wait_for_timeout(500)
            dlg.get_by_role("button", name=cfg["register_button_text"]).click(timeout=10000)
        page.wait_for_timeout(3000)
        snap(page, "apos-cadastrar")
        # algumas telas pedem confirmação extra
        for label in ("Confirmar", "Sim", "OK"):
            b = page.get_by_role("button", name=label, exact=True)
            if b.count():
                b.first.click()
                page.wait_for_timeout(2000)
                break
    finally:
        page.close()


def check_once(ctx, cfg: dict, target: dict, state: dict, dry_run: bool) -> None:
    """Checa UM evento. `target` = {"name", "auto_register"}; `state` = estado só desse evento."""
    name = target["name"]
    ev = fetch_event(ctx, cfg, name)
    if ev is None:
        log(f'"{name}": ainda não aparece na lista')
        if not state.get("missing_notified"):
            notify("Evento nao listado", f'"{name}" não está na lista (ainda). Continuo vigiando.', "low")
            state["missing_notified"] = True
        return
    state.pop("missing_notified", None)

    if ev.get("userSignedToCompetition"):
        log("você já está inscrito")
        state["registered"] = True
        return

    slots = slots_of(ev)
    msg = (ev.get("eventSlotsAvailability") or {}).get("message") or ""
    log(f"{ev['name']} | vagas: {slots} {msg}")
    prev = state.get("last_slots")
    state["last_slots"] = slots
    if slots <= 0:
        state.pop("failures", None)
        return
    if state.get("failures", 0) >= 3:  # já tentei 3x sem sucesso; não insisto a cada 5 min
        return

    link = cfg["events_url"]
    if dry_run or not target["auto_register"]:
        if prev != slots:
            notify("Vaga abriu!", f'{ev["name"]}: {slots} vaga(s). Auto-inscrição desligada.', "urgent", link)
        return

    log("VAGA ABERTA — tentando inscrever")
    try:
        register_via_ui(ctx, cfg, ev, name)
    except Exception as e:
        log(f"falha na inscrição automática: {e}")
    again = fetch_event(ctx, cfg, name)
    if again and again.get("userSignedToCompetition"):
        state["registered"] = True
        notify("Inscrito!", f'Você foi cadastrado em {ev["name"]}.', "urgent", link)
    else:
        state["failures"] = state.get("failures", 0) + 1
        if state["failures"] <= 3:  # evita spam
            notify("Vaga abriu - entre agora!", f'{ev["name"]}: {slots} vaga(s). Não consegui inscrever; faça manualmente.',
                   "urgent", link)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--test-notify", action="store_true")
    args = ap.parse_args()

    if args.test_notify:
        notify("Teste", "Monitor de eventos funcionando.", "default")
        return

    cfg = load_config()
    state = load_state()
    state.pop("registered", None)  # formato antigo (um evento só)
    evstates = state.setdefault("events", {})
    for st in evstates.values():  # reconfere pela API a cada execução (inscrição pode ter sido cancelada no site)
        st.pop("registered", None)
        st.pop("failures", None)
    pending = lambda: [t for t in cfg["events"] if not evstates.get(norm(t["name"]), {}).get("registered")]
    storage = os.environ.get("SESSION_STATE_FILE", str(HERE / "storage_state.json"))
    if not Path(storage).exists():
        sys.exit("storage_state.json não encontrado. Rode login.py primeiro.")

    deadline = time.time() + (0 if args.once or args.dry_run else cfg["run_seconds"])
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        ctx = browser.new_context(storage_state=storage)
        try:
            expired = False
            while True:
                for target in pending():
                    try:
                        check_once(ctx, cfg, target, evstates.setdefault(norm(target["name"]), {}), args.dry_run)
                    except SessionExpired as e:
                        log(f"sessão expirada: {e}")
                        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
                        if state.get("expired_notified") != today:
                            notify("Sessao expirada", "Faça login de novo (login.py) e atualize o secret SESSION_STATE.")
                            state["expired_notified"] = today
                        expired = True
                        break
                    except PWError as e:
                        log(f"erro de rede/navegador: {e}")
                    save_state(state)
                if expired or not pending() or time.time() >= deadline:
                    break
                time.sleep(cfg["poll_interval_seconds"])
        finally:
            save_state(state)
            browser.close()


if __name__ == "__main__":
    main()
