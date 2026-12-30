# Correção Total dos Achados — Análise 2026-12-30

**Status desta página: checklist vivo.** Use `git pull` + esta página para continuar de outro PC.
Última atualização: 2026-12-30 (commit `7e18cfc`).

## Resumo
Análise completa do projeto (8 subsistemas, ~84 achados → 61 itens acionáveis).
**Feito: 5 itens (8% do checklist; ~20–25% do risco crítico/alto resolvido).**
O commit `7e18cfc` trouxe C1, H5, H7, M-toctou, M-estorno (código, **sem testes dedicados ainda**).

## Regras de execução (para quem continuar)
- Backend: venv em `backend/.venv` (Python 3.12): `backend/.venv/Scripts/python.exe -m pytest tests -q`.
- Cada item deve ter **teste** que o prova (backend/tests/ ou web/src/**/*.test.ts).
- Mensagens de erro/API em pt-BR; helpers em `backend/app/routes/_graph_helpers.py`.
- Suítes de evidência finais: pytest completo + `ruff check app tests` + `pnpm exec tsc --noEmit` + `pnpm exec eslint . --quiet` + `pnpm test` + `pnpm exec next build` + `pnpm test:e2e`.
- O plano de execução detalhado (ordem, escopo de arquivos por frente) está em `.claude/gate/PLAN.md` (gitignored — é o scratch local; este doc é o canônico versionado).

## Checklist (C = crítico, H = alta, M = média, L = baixa)

### FEITOS (commit 7e18cfc)
| ID | Item | Onde | Prova pendente |
|----|------|------|----------------|
| C1 | IDOR `POST /analyze` via `persist_id` (leitura de cache + escrita em grafo alheio) | `backend/app/routes/graphs.py` (`analyze_live`, `_live_cache_hit`) | FALTA teste de isolamento A↔B |
| H5 | `/compare` contornava DLP/orçamento/runtime do usuário | `backend/app/routes/graphs.py` (`compare`) | FALTAM testes 403/429/413 |
| H7 | `base_url` anti-SSRF + consentimento keyado na URL (não no provider) | `backend/app/services/ai_settings.py`, `routes/settings.py` | FALTAM testes |
| M-toctou | Orçamento diário c/ UPDATE condicional atômico + `refund_analyze` | `backend/app/services/ai_usage.py` | FALTA teste de race |
| M-estorno | `agents_done==0` estorna a cota (3 call-sites) | `backend/app/routes/graphs.py` | FALTA teste provider-caído |

### PENDENTES — Críticos
| ID | Item | Onde / o que fazer |
|----|------|--------------------|
| C2+C3 | Guard de boot em produção: JWT secret forte e `ARCHIA_ENCRYPTION_SECRET` obrigatórios (hoje defaults públicos sem fail-fast) | `backend/app/config.py:17`, `backend/app/main.py` (lifespan), `backend/app/services/secret_crypto.py` (criar `validar_secrets_no_boot()`); testar produção→erro/dev→ok |
| C4 | XSS armazenado no embed SVG (labels crus + `dangerouslySetInnerHTML`) | `web/src/lib/embed-svg.ts:108-109` — escaper `& < > " '` (par do `backend/app/services/embed_svg.py:_esc`); teste com label `<img onerror>` |

### PENDENTES — Altas
| ID | Item | Onde |
|----|------|------|
| H6 | Seed SENIOR/CHANGEPASSWORD em todo env não-production | `backend/app/seed.py:22-33` + `main.py:66-71`: gate só em `development` ou `SEED_DEFAULT_USER=1`; senha fora do stdout em não-dev |
| H8 | `sessions.token String(255)` < JWT ~260 → login 500 em Postgres | `backend/app/models/session.py:18` → 512 + migração 0007 |
| H9 | 4 models fora do metadata do alembic + 2 tabelas sem migração (risco `drop_table` no autogenerate) | `backend/alembic/env.py:8-20` importar AdrRecord, AiUsage, PasswordResetCode, ProjectAccess; migração 0007 cria `adr_records`/`ai_usage` (if_not_exists) |
| H10 | `/embed` morto (regressão do commit `77aedda`: `?graph=` nunca hidrata) | `web/src/app/embed/page.tsx:14,29-33` — re-hidratar via lazy initializer c/ guard SSR + `?theme=` |
| H11 | `AuthGuard` bloqueia `/share` e `/embed` para anônimo (middleware declara públicos) | `web/src/components/auth/AuthGuard.tsx:8-11` + `web/middleware.ts` — constante única de rotas públicas nos dois |
| H12 | `private_catalog` sem gate de ownership + catálogo "default" compartilhado + get-or-create em corrida | `backend/app/routes/private_catalog.py:48-149` — catálogo por `user.id`, gate `get_graph_or_404`, guard |
| H13 | Rota WS legado: sockets fora do sweeper (20 peers-fantasma) | `backend/app/routes/ws.py:554-608` — registrar em `_socket_health` |
| H14 | `backend/.env.example` em cp1252 (byte 0x97) → crash `UnicodeDecodeError` no dotenv em máquina limpa | regravar em UTF-8 |
| H15 | `start-api.ps1` resolve o PARENT da raiz do repo (`d:\`) | `start-api.ps1:8` → `Set-Location (Join-Path $PSScriptRoot 'backend')` |
| H16 | Collab: `markTouched` em grafo vazio nunca marca → perda silenciosa de nó local no merge | `web/src/lib/collab.ts:366-384` — comparar contra baseline |

### PENDENTES — Médias (31)
`M-run_scenario` (insights.py: rate limit + docstring), `M-list_graphs` (graphs.py: subquery + tiebreaker),
`M-iac` (iac_generator.py:330 allocated_storage cru no HCL), `M-livedoc` (live_doc.py:160,200 markdown cru),
`M-heaviest` (projects.py:165-191 sem ORDER BY no SQL), `M-writeguard` (guard em ~14 rotas de escrita),
`M-binario` (ws.py: frame binário → AttributeError), `M-analysenocliente` (ws.py `_STATE_FIELDS` remove 'analysis' + collab_persist.py:63),
`M-textmermaid` (diagrams.py:24-34 project_id virou query param), `M-audit` (audit.py: create/delete não gravados — FK SET NULL, except pass, previous/new vazios, ação inferida errada, path morto '/graphs/'),
`M-ensure-sqlite` (main.py:85-211 não cobre colunas 0005/0006), `M-registrar` (register sem rate limit),
`M-recup-pii` (auth.py:272 código+telefone no log), `M-isprod` (auth.py:34 os.environ na importação),
`M-health` (health.py sem ping de banco), `M-logout` (Bearer não invalidado — documentar + purge de sessions expiradas),
`M-swjs` (sw.js: install falha p/ anônimo, cache v1 sem atualização, API só por prefixo+porta),
`M-admin` (admin/users: r.ok ignorado, inglês hardcoded, sem navegação), `M-wizard` (FirstProjectWizard nunca abre + loadProjects 2×),
`M-errhandling` (deleteProject sem catch, share err.message cru, admin silencioso), `M-fetchprofile` (rede ≠ logout; só 401),
`M-i18n-doc` (setLocale/RTL mortos — honestizar), `M-runanalyze` (análise obsoleta em voo), `M-excali-remote` (remote pulado nunca re-aplicado),
`M-history` (160 snapshots profundos no sessionStorage a cada mutação), `M-docslice` (_pendingTimeout em módulo, 2 instâncias se cancelam),
`M-autolayout` (zonas aninhadas não reposicionam; byId morto), `M-drawio` (labels de aresta nunca emitidos),
`M-mermaid-esc` (aspas em labels quebram mermaid/plantuml; c4 já escapa), `M-indexes` (4 colunas de hot path sem índice → migração 0007).

### PENDENTES — Baixas (14)
`L-snap` (DesignCanvas 120 vs LOD 150), `L-dashdraw` (keyframes inexistente), `L-theme-x` (Excalidraw light fixo),
`L-badge` (refresh de user recria provider/WS), `L-middleware-slash` ('/' casa qualquer path), `L-applayout` (AppLayout.tsx morto — remover),
`L-compose` (propagar ARCHIA_ENCRYPTION_SECRET + healthcheck web→backend), `L-gitignore` (typo 'web/test-results.json/'),
`L-dockerignore` (raiz morta — remover), `L-tags` (imagens flutuantes — documentar pin por digest),
`L-starts` (verificação de versão Python/pnpm; criar start-web.ps1), `L-readme` (npm→pnpm; estrutura desatualizada),
`L-docs-index` (6 docs fora do índice), `L-obsoleto` (banner em AUDIT-COMPLETO.md e GAPS-POR-PRIORIDADE.md), `L-deploy-doc` (seção produção no DEPLOY.md).

### LIMITAÇÕES HONESTAS (decididas, não fazer agora)
- Hash chain de auditoria (integridade forense) — documentar como roadmap.
- i18n com 2ª língua, toast global de erro, lane de Postgres na CI — documentados.

## Evidência (números medidos)
- Suíte backend antes dos fixes: ~660 funções `def test_` em 53 arquivos (contagem estática).
- Após `7e18cfc`: suíte completa em execução de fundo (resultados a registrar aqui).
- Playwright: chromium instalado em `C:/Users/User/AppData/Local/ms-playwright`; 27 specs em 7 arquivos.
