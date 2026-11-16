from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.graph import new_uuid


class AdrRecord(Base):
    """ADR (Architectural Decision Record) persistente no banco por projeto.

    Uma linha por (project_id, slug): re-salvar um ADR atualiza o registro
    (upsert), nunca duplica — ver `app/services/adr_store.py`. Encerra a
    persistência de ADRs como markdown no filesystem.

    DDL: dev/teste criam a tabela via `Base.metadata.create_all`
    (lifespan do main.py + fixtures dos testes). Em produção com Postgres
    o caminho preferido é `alembic upgrade head` (mesma restrição documentada
    no comentário de main.py:61 — create_all não altera tabelas existentes).
    """

    __tablename__ = "adr_records"
    __table_args__ = (UniqueConstraint("project_id", "slug", name="uq_adr_records_project_slug"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    project_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # Slug estável (derivado do id/título do ADR) — chave de upsert por projeto.
    slug: Mapped[str] = mapped_column(String(64), nullable=False)
    # Id original enviado pelo cliente (ex.: "ADR-001"); vazio quando ausente.
    adr_id: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    title: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    status: Mapped[str] = mapped_column(String(40), nullable=False, default="proposto")
    context: Mapped[str] = mapped_column(Text, nullable=False, default="")
    decision: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # JSON array de strings (consequências documentadas).
    consequences_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
