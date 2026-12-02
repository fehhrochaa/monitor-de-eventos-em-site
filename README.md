# Monitor de eventos em site

Vigia a lista de eventos de um site (que exige login), detecta quando um evento ganha vaga e, se configurado, se inscreve sozinho. Avisa no celular via [ntfy](https://ntfy.sh).

## Configuração
Copie `config.example.json` para `config.json` e edite:
- `events_url`: página que lista os eventos
- `events`: lista de `{ "name": "...", "auto_register": true|false }` (aceita trecho do nome; ignora maiúsculas e acentos)
- `auto_register: false` = só avisa, não se inscreve

`config.json` está no `.gitignore`: **não vai para o repositório**.

## Uso local
```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt && python -m playwright install chromium
# login manual uma vez (veja o topo de login.py) e depois:
export NTFY_TOPIC=seu-topico-aleatorio
python monitor.py --test-notify   # push de teste
python monitor.py --dry-run       # detecta, não se inscreve
```

## Nuvem (GitHub Actions)
O workflow roda a cada 5 min e, dentro de cada execução, checa a cada ~25 s. Secrets necessários (Settings → Secrets → Actions):
- `SESSION_STATE`: conteúdo do `storage_state.json` gerado pelo `login.py`
- `NTFY_TOPIC`: tópico ntfy (use um nome longo e aleatório; ele funciona como senha)
- `MONITOR_CONFIG`: conteúdo do seu `config.json`

Teste em Actions → monitor-de-eventos → Run workflow (marque `dry_run`).

## Sessão expirada
Chega um push "Sessao expirada". Rode `login.py` de novo e atualize o secret `SESSION_STATE`.
