"""Salva a sessão do site depois que VOCÊ faz login num Chrome normal.

Por que assim: o captcha costuma reprovar navegadores abertos por automação.
Aqui você abre o Chrome comum (com porta de depuração), faz login e resolve
o captcha normalmente; o script apenas lê os cookies da sessão.

Passo 1 (terminal): abrir o Chrome com perfil separado
  open -na "Google Chrome" --args --remote-debugging-port=9222 --user-data-dir="$HOME/.fr-chrome"
Passo 2: no Chrome que abriu, entre no site configurado em config.json e faça login.
Passo 3: python login.py   (e aperte ENTER quando a lista de eventos aparecer)
"""
import json
from pathlib import Path

from playwright.sync_api import sync_playwright

HERE = Path(__file__).parent
CONFIG = json.loads((HERE / "config.json").read_text(encoding="utf-8"))
OUT = HERE / "storage_state.json"


def main() -> None:
    input(
        "Chrome aberto com --remote-debugging-port=9222, logado e com a lista "
        "de eventos visível?\nAperte ENTER para salvar a sessão... "
    )
    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp("http://localhost:9222")
        context = browser.contexts[0]
        context.storage_state(path=str(OUT))
        browser.close()
    print(f"\nSessão salva em {OUT}")
    print("Teste: python monitor.py --dry-run")
    print("Nuvem: gh secret set SESSION_STATE < storage_state.json")


if __name__ == "__main__":
    main()
