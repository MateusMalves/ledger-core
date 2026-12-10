# Ledger Core

Livro-razão de partida dobrada em Python (FastAPI + SQLAlchemy 2.0 +
Alembic + PostgreSQL/SQLite): plano de contas, períodos contábeis,
lançamentos balanceados com rascunho → postagem → reversão, idempotência
por chave, saldos por conta e trial balance.

Dinheiro é sempre inteiro em centavos (`*_cents`). Nenhum float toca em
valor monetário: a invariante débito = crédito é verificada em inteiros.

## O que demonstra

- **Modelagem**: `Account`, `AccountingPeriod`, `JournalEntry`,
  `JournalLine` com FKs, enums de tipo/status, unique
  `(code, currency)` em contas, `(entry_id, position)` nas linhas,
  `reversal_of_id` único (um lançamento só pode ser revertido uma vez) e
  checks no banco: linha unilateral (`ck_line_one_sided` — exatamente um
  lado > 0) e período com `end_date >= start_date`.
- **Invariante de balanceamento em duas camadas**: schema/validação na
  criação do rascunho (soma de débitos = soma de créditos > 0, contas
  existentes e ativas) e constraint no banco garantindo que nenhuma linha
  nasça zerada ou bilateral, mesmo fora da API.
- **Idempotência de criação**: header `Idempotency-Key` com fingerprint
  SHA-256 do payload canônico persistido. Replay com o mesmo payload
  devolve o mesmo lançamento (HTTP 200, sem duplicar); mesma chave com
  payload diferente → 409. Na corrida entre workers, quem perde o insert
  na unique relê a chave após o rollback e devolve o lançamento vencedor
  como replay (payload igual) ou 409 (payload diferente) — testado com
  threads/sessões independentes.
- **State machine de lançamento**: `draft → posted → reversed`. Rascunho
  não entra em saldo nenhum; postar duas vezes → 409; reverter rascunho
  → 409; reverter duas vezes → 409.
- **Reversão como lançamento espelho**: cria um lançamento já postado com
  débitos/créditos trocados e `reversal_of_id` apontando para o original,
  que passa a `reversed`. Nada é apagado nem editado — o histórico fica.
  Reverter uma reversão é permitido (recompõe o efeito original).
- **Moeda única por lançamento**: todas as contas de um lançamento têm a
  mesma moeda; misturar BRL e USD → 422. Sem pernas de FX neste escopo —
  débito em BRL contra crédito em USD fecha aritmeticamente, mas não é
  um lançamento contábil válido.
- **Períodos contábeis**: criação rejeita sobreposição de datas (409),
  com garantia no banco contra corrida: exclusion constraint sobre
  `daterange` no PostgreSQL e trigger de sobreposição no SQLite
  (escritores serializados); violação vira 409 de domínio.
  período fechado bloqueia postagem e reversão datadas dentro dele
  (409). Criar rascunho datado em período fechado é permitido — o guard
  é na postagem, decisão pinada em teste. Reversão datada no período
  seguinte (aberto) funciona, que é o fluxo contábil real de estorno.
- **Saldos**: calculados por `SUM` sobre linhas de lançamentos `posted` +
  `reversed` (o original revertido continua contando; a reversão zera o
  efeito). Saldo respeita a natureza da conta (asset/expense são
  devedoras; liability/equity/income credoras) e aceita corte `as_of`.
  Trial balance agrupa os totais **por moeda** (`currencies[]`, cada uma
  com seu `balanced`) e nunca soma moedas diferentes.
- **Auth demo por API key compartilhada** (`X-API-Key`, comparada com
  `hmac.compare_digest`, via env `LEDGER_API_KEY`).

## Como rodar

### Local (SQLite)

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
alembic upgrade head
python -m scripts.seed   # chart demo + período + 2 lançamentos postados
uvicorn app.main:app --reload   # http://localhost:8000/docs
```

### Docker Compose (PostgreSQL)

```bash
docker compose up --build       # API em http://localhost:8005/docs
```

### Testes

```bash
pytest -q
ruff check app tests scripts
```

A CI roda `ruff`, `alembic upgrade head` contra PostgreSQL 16 e `pytest`.

## Fluxo rápido (curl)

```bash
KEY=demo-ledger-key
H="X-API-Key: $KEY"

# 1) Plano de contas
CASH=$(curl -s -X POST localhost:8000/accounts -H "$H" -H 'Content-Type: application/json' \
  -d '{"code":"1000","name":"Cash","type":"asset"}' | python -c 'import sys,json;print(json.load(sys.stdin)["id"])')
REV=$(curl -s -X POST localhost:8000/accounts -H "$H" -H 'Content-Type: application/json' \
  -d '{"code":"4000","name":"Revenue","type":"income"}' | python -c 'import sys,json;print(json.load(sys.stdin)["id"])')

# 2) Período aberto
curl -s -X POST localhost:8000/periods -H "$H" -H 'Content-Type: application/json' \
  -d '{"label":"2026-12","start_date":"2026-12-01","end_date":"2026-12-31"}'

# 3) Lançamento (rascunho) com idempotência
curl -s -X POST localhost:8000/entries -H "$H" -H 'Idempotency-Key: sale-1' \
  -H 'Content-Type: application/json' \
  -d "{\"memo\":\"Sale\",\"entry_date\":\"2026-12-01\",\"lines\":[{\"account_id\":\"$CASH\",\"debit_cents\":10000},{\"account_id\":\"$REV\",\"credit_cents\":10000}]}"

# 4) Postar, ver saldo e trial balance
curl -s -X POST localhost:8000/entries/<entry_id>/post -H "$H"
curl -s localhost:8000/accounts/$CASH/balance -H "$H"
curl -s localhost:8000/trial-balance -H "$H"
```

## Limitações honestas

- **Auth demo-grade**: uma única chave compartilhada via env. Sem
  multi-tenancy, sem usuários, sem trilha de quem postou/reverteu.
- **Ledger único por processo**: contas são globais (unique por
  código+moeda). Sem FX: lançamento multimoeda é rejeitado, não
  convertido.
- **Imutabilidade também no banco**: além de não haver endpoints de
  update/delete, triggers (migration `0002`, instalados também no
  caminho `create_all`) bloqueiam UPDATE/DELETE em lançamentos
  postados/revertidos e suas linhas, nos dois bancos. A única mutação
  legal de um postado é o flip `posted → reversed` sem tocar em outra
  coluna; rascunhos continuam mutáveis/apagáveis no banco. Quem tem
  escrita direta no banco ainda pode criar um rascunho e postá-lo por
  SQL, pulando a validação do serviço — trigger não substitui controle
  de acesso ao banco.
- **Saldos são computados sob demanda** (`SUM` sobre as linhas postadas),
  sem materialização nem snapshot de fechamento. Correto e simples;
  em volumes grandes pediria tabela de saldos ou agregação incremental.
- **Sem centros de custo, histórico de auditoria, anexos ou exportação**
  (CSV/Excel). Sem arredondamento: centavos inteiros, nada a arredondar.
- As migrations são portáveis SQLite/PostgreSQL. A suíte roda em SQLite;
  a CI roda `alembic upgrade head` em PostgreSQL 16 e, sobre esse banco
  migrado, o teste gated de PostgreSQL (corrida de idempotência,
  triggers de imutabilidade e exclusion constraint de períodos). A
  suíte completa não roda contra PostgreSQL.
