import asyncio
import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import settings
from app.database import Base, engine
from app.logging_config import (
    ApiVersionRewriteMiddleware,
    CorrelationIdMiddleware,
    configure_logging,
)
from app.middleware.audit import AuditMiddleware
from app.models import (  # noqa: F401 — register metadata
    AdrRecord,
    AiSettings,
    AiUsage,
    AuditEntry,
    Comment,
    Graph,
    GraphVersion,
    Project,
    Session,
    SimulationScenario,
    User,
)
from app.routes.acl import router as acl_router
from app.routes.audit import router as audit_router
from app.routes.auth import router as auth_router
from app.routes.boundary import router as boundary_router
from app.routes.annotation import router as annotation_router
from app.routes.comments import router as comments_router
from app.routes.cost import router as cost_router
from app.routes.embed import router as embed_router
from app.routes.share import router as share_router
from app.routes.governance import router as governance_router
from app.routes.graphs import router as graphs_router
from app.routes.health import router as health_router
from app.routes.network import router as network_router
from app.routes.insights import router as insights_router
from app.routes.diagrams import router as diagrams_router
from app.routes.private_catalog import router as private_catalog_router
from app.routes.profile import router as profile_router
from app.routes.projects import router as projects_router
from app.routes.resilience import router as resilience_router
from app.routes.settings import router as settings_router
from app.routes.simulations import router as simulations_router
from app.routes.threat import router as threat_router
from app.routes.users import router as users_router
from app.routes.wiki import router as wiki_router
from app.routes.ws import router as ws_router, set_main_loop
from app.seed import seed_default_users

configure_logging(level=settings.log_level, json_logs=settings.log_json)
logger = logging.getLogger("archia")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Tests / SQLite local: create_all. Postgres prod: prefer `alembic upgrade head`.
    Base.metadata.create_all(bind=engine)
    _ensure_sqlite_columns()
    # P1.8 — seed do usuário default SÓ em desenvolvimento, ou com opt-in
    # explícito SEED_DEFAULT_USER=1. Em produção a conta SENIOR/CHANGEPASSWORD
    # jamais é criada implicitamente.
    _seed_enabled = os.environ.get("SEED_DEFAULT_USER", "").strip() == "1" or settings.archia_env.lower() != "production"
    if _seed_enabled:
        seed_default_users()
    else:
        logger.info("archia_seed_skipped (production, sem SEED_DEFAULT_USER=1)")
    set_main_loop(asyncio.get_running_loop())
    logger.info(
        "archia_started cors=%s db=%s env=%s",
        settings.origin_list,
        settings.database_url.split("@")[-1] if "@" in settings.database_url else settings.database_url,
        settings.archia_env,
    )
    yield
    set_main_loop(None)


def _ensure_sqlite_columns() -> None:
    """SQLite create_all não altera tabelas existentes — adiciona colunas novas se faltar."""
    if not settings.database_url.startswith("sqlite"):
        return
    from sqlalchemy import inspect, text

    inspector = inspect(engine)
    existing = set(inspector.get_table_names())
    with engine.begin() as conn:
        if "projects" not in existing:
            conn.execute(text("""
                CREATE TABLE projects (
                    id VARCHAR(36) NOT NULL PRIMARY KEY,
                    name VARCHAR(200) NOT NULL,
                    context TEXT NOT NULL DEFAULT '',
                    nfr_json TEXT NOT NULL DEFAULT '{}',
                    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
            """))
        if "graphs" in existing and "project_id" not in {
            c["name"] for c in inspector.get_columns("graphs")
        }:
            conn.execute(text("ALTER TABLE graphs ADD COLUMN project_id VARCHAR(36) NULL"))
        if "graphs" in existing and "context_text" not in {
            c["name"] for c in inspector.get_columns("graphs")
        }:
            conn.execute(text("ALTER TABLE graphs ADD COLUMN context_text TEXT NOT NULL DEFAULT ''"))
        if "graphs" in existing and "nfr_json" not in {
            c["name"] for c in inspector.get_columns("graphs")
        }:
            conn.execute(text("ALTER TABLE graphs ADD COLUMN nfr_json TEXT NOT NULL DEFAULT '{}'"))
        if "graphs" in existing and "share_token" not in {
            c["name"] for c in inspector.get_columns("graphs")
        }:
            conn.execute(text("ALTER TABLE graphs ADD COLUMN share_token VARCHAR(64) NULL"))
        if "comments" not in existing:
            conn.execute(text("""
                CREATE TABLE comments (
                    id VARCHAR(36) NOT NULL PRIMARY KEY,
                    graph_id VARCHAR(36) NOT NULL REFERENCES graphs(id) ON DELETE CASCADE,
                    node_id VARCHAR(36) NULL,
                    text TEXT NOT NULL,
                    author VARCHAR(200) NOT NULL DEFAULT 'anonymous',
                    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
            """))
        if "graphs" in existing and "owner_team" not in {
            c["name"] for c in inspector.get_columns("graphs")
        }:
            conn.execute(text("ALTER TABLE graphs ADD COLUMN owner_team VARCHAR(80) NULL"))
        graph_cols = {c["name"] for c in inspector.get_columns("graphs")} if "graphs" in existing else set()
        for col, ddl in [
            ("diagram_kind", "ALTER TABLE graphs ADD COLUMN diagram_kind VARCHAR(32) NULL"),
            ("parent_graph_id", "ALTER TABLE graphs ADD COLUMN parent_graph_id VARCHAR(36) NULL"),
            ("c4_parent_node_id", "ALTER TABLE graphs ADD COLUMN c4_parent_node_id VARCHAR(36) NULL"),
        ]:
            if "graphs" in existing and col not in graph_cols:
                conn.execute(text(ddl))
        if "comments" in existing:
            cols = {c["name"] for c in inspector.get_columns("comments")}
            for col, ddl in [
                ("position_x", "ALTER TABLE comments ADD COLUMN position_x FLOAT NULL"),
                ("position_y", "ALTER TABLE comments ADD COLUMN position_y FLOAT NULL"),
                ("resolved", "ALTER TABLE comments ADD COLUMN resolved BOOLEAN NOT NULL DEFAULT 0"),
                ("assignee", "ALTER TABLE comments ADD COLUMN assignee VARCHAR(200) NULL"),
                ("mentions_json", "ALTER TABLE comments ADD COLUMN mentions_json TEXT NOT NULL DEFAULT '[]'"),
                ("thread_parent_id", "ALTER TABLE comments ADD COLUMN thread_parent_id VARCHAR(36) NULL"),
            ]:
                if col not in cols:
                    conn.execute(text(ddl))
        if "simulation_scenarios" not in existing:
            conn.execute(text("""
                CREATE TABLE simulation_scenarios (
                    id VARCHAR(36) NOT NULL PRIMARY KEY,
                    graph_id VARCHAR(36) NOT NULL REFERENCES graphs(id) ON DELETE CASCADE,
                    name VARCHAR(200) NOT NULL,
                    payload_json TEXT NOT NULL DEFAULT '{}',
                    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
            """))
        if "graph_access" not in existing:
            conn.execute(text("""
                CREATE TABLE graph_access (
                    id VARCHAR(36) NOT NULL PRIMARY KEY,
                    graph_id VARCHAR(36) NOT NULL REFERENCES graphs(id) ON DELETE CASCADE,
                    team VARCHAR(80) NOT NULL,
                    role VARCHAR(20) NOT NULL DEFAULT 'read',
                    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(graph_id, team)
                )
            """))
        if "audit_entries" not in existing:
            conn.execute(text("""
                CREATE TABLE audit_entries (
                    id VARCHAR(36) NOT NULL PRIMARY KEY,
                    graph_id VARCHAR(36) NOT NULL REFERENCES graphs(id) ON DELETE CASCADE,
                    user_email VARCHAR(200) NOT NULL,
                    action VARCHAR(50) NOT NULL,
                    entity_type VARCHAR(50) NOT NULL,
                    entity_id VARCHAR(36) NULL,
                    previous_state TEXT NOT NULL DEFAULT '{}',
                    new_state TEXT NOT NULL DEFAULT '{}',
                    ip_address VARCHAR(45) NULL,
                    user_agent VARCHAR(500) NULL,
                    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
            """))
        if "graph_boundary_contracts" not in existing:
            conn.execute(text("""
                CREATE TABLE graph_boundary_contracts (
                    id VARCHAR(36) NOT NULL PRIMARY KEY,
                    graph_id VARCHAR(36) NOT NULL REFERENCES graphs(id) ON DELETE CASCADE,
                    source_zone VARCHAR(100) NOT NULL,
                    target_zone VARCHAR(100) NOT NULL,
                    protocol VARCHAR(50) NOT NULL DEFAULT 'async',
                    description TEXT NOT NULL DEFAULT '',
                    sla_ms INTEGER NULL,
                    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
            """))
        if "ai_settings" in existing and "llm_data_consent" not in {
            c["name"] for c in inspector.get_columns("ai_settings")
        }:
            conn.execute(text("ALTER TABLE ai_settings ADD COLUMN llm_data_consent VARCHAR(8) NOT NULL DEFAULT 'false'"))


app = FastAPI(title=settings.app_name, version="0.1.0", lifespan=lifespan, strict_slashes=False)
app.add_middleware(AuditMiddleware)
app.add_middleware(CorrelationIdMiddleware)
app.add_middleware(ApiVersionRewriteMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.origin_list,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS", "PATCH"],
    allow_headers=["Content-Type", "Authorization", "X-Request-ID", "If-Match"],
    expose_headers=["Content-Type", "Authorization", "X-Request-ID", "Deprecation", "Link", "Sunset", "ETag"],
    max_age=600,
)
app.include_router(health_router)
app.include_router(acl_router)
app.include_router(boundary_router)
app.include_router(governance_router)
app.include_router(graphs_router)
app.include_router(diagrams_router)
app.include_router(comments_router)
app.include_router(annotation_router)
app.include_router(audit_router)
app.include_router(insights_router)
app.include_router(embed_router)
app.include_router(share_router)
app.include_router(private_catalog_router)
app.include_router(projects_router)
app.include_router(settings_router)
app.include_router(simulations_router)
app.include_router(auth_router)
app.include_router(profile_router)
app.include_router(users_router)
app.include_router(resilience_router)
app.include_router(cost_router)
app.include_router(network_router)
app.include_router(threat_router)
app.include_router(wiki_router)
app.include_router(ws_router)
