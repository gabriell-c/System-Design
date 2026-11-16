"""P0.4.1 — ADRs persistidos no banco por projeto (fim da escrita em FS).

`save_project_adrs` faz upsert por slug: re-salvar o mesmo ADR atualiza o
registro, nunca duplica. `list_project_adrs` devolve os ADRs do projeto nos
mesmos campos que a rota aceita em input (+ slug). Nenhum caminho de
filesystem é exposto em resposta de API.
"""

from __future__ import annotations

import json
import re

from sqlalchemy.orm import Session

from app.models.adr import AdrRecord
from app.models.graph import new_uuid

# Padrão de slug atual (herdado do _slug antigo de governance.py).
ADR_SLUG_FALLBACK = "adr"
ADR_SLUG_MAX_LEN = 60
DEFAULT_ADR_STATUS = "proposto"


def adr_slug(adr: dict) -> str:
    """Slug estável de um ADR: `re.sub(r"[^a-z0-9]+", "-", (id or title).lower()).strip("-")[:60] or "adr"`."""
    base = str(adr.get("id") or adr.get("title") or "").strip()
    slug = re.sub(r"[^a-z0-9]+", "-", base.lower()).strip("-")
    return slug[:ADR_SLUG_MAX_LEN] or ADR_SLUG_FALLBACK


def _consequences_list(adr: dict) -> list[str]:
    """Normaliza `consequences` para list[str] (escalar vira 1 item; None vira vazio)."""
    consequences = adr.get("consequences")
    if isinstance(consequences, list):
        return [str(item) for item in consequences]
    if consequences:
        return [str(consequences)]
    return []


def save_project_adrs(db: Session, project_id: str, adrs: list[dict]) -> list[str]:
    """Upsert de ADRs no projeto (chave: slug). Retorna os slugs na ordem recebida."""
    slugs: list[str] = []
    for adr in adrs:
        slug = adr_slug(adr)
        record = (
            db.query(AdrRecord)
            .filter(AdrRecord.project_id == project_id, AdrRecord.slug == slug)
            .first()
        )
        if record is None:
            record = AdrRecord(id=new_uuid(), project_id=project_id, slug=slug)
            db.add(record)
        record.title = str(adr.get("title") or "")
        record.adr_id = str(adr.get("id") or "")[:64]
        record.status = str(adr.get("status") or DEFAULT_ADR_STATUS)
        record.context = str(adr.get("context") or "")
        record.decision = str(adr.get("decision") or "")
        record.consequences_json = json.dumps(_consequences_list(adr), ensure_ascii=False)
        slugs.append(slug)
    db.commit()
    return slugs


def list_project_adrs(db: Session, project_id: str) -> list[dict]:
    """ADRs do projeto: id (id enviado, ou PK do registro quando ausente),
    key/slug, title, status, context, decision, consequences."""
    records = (
        db.query(AdrRecord).filter(AdrRecord.project_id == project_id).order_by(AdrRecord.slug).all()
    )
    out: list[dict] = []
    for record in records:
        consequences = json.loads(record.consequences_json or "[]")
        out.append(
            {
                "id": record.adr_id or record.id,
                "key": record.slug,
                "slug": record.slug,
                "title": record.title,
                "status": record.status,
                "context": record.context,
                "decision": record.decision,
                "consequences": consequences if isinstance(consequences, list) else [],
            }
        )
    return out
