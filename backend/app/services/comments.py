"""P1.4.2/P1.11 — @mentions parsing, notification hooks e moderação de comentários.

A moderação (editar/remover) é centralizada aqui para que as rotas de
comentários e anotações compartilhem a MESMA regra (autor, dono do grafo,
ou papel senior) em vez de cada rota reimplementar à mão.
"""

from __future__ import annotations

import logging
import re

from sqlalchemy.orm import Session

from app.models.graph import Comment, Graph
from app.models.user import User

logger = logging.getLogger("archia.comments")

# R8 — mention = e-mail OU @palavra com ≥2 chars. `@a` deixa de contar;
# `@ab`, `@pedro` e e-mails (`@pedro@x.io` → "pedro@x.io") continuam.
# Alternativa de e-mail primeiro: "@pedro@x.io" captura o e-mail inteiro,
# não o "pedro" solto. Dedup preserva ordem de primeira aparição.
MENTION_RE = re.compile(r"@((?:[\w.+-]+@[\w.-]+\.\w+)|(?:[\w.-]{2,}))")


def extract_mentions(text: str) -> list[str]:
    """Extrai @mentions do texto (função pura, R8).

    Regra: e-mail OU @palavra com ≥2 chars — `@a` não conta; `@ab`, `@pedro`
    e `@pedro@x.io` contam. Duplicatas saem mantendo a ordem da primeira
    aparição.
    """
    return list(dict.fromkeys(MENTION_RE.findall(text)))


def notify_mentions(mentions: list[str], graph_id: str, text: str) -> None:
    """Log de menções — hook para canal real (email/Slack/in-app) — roadmap.

    Assinatura mantida de propósito: o consumidor real (canal fora do app)
    entra aqui depois; por enquanto é log-only.
    """
    for mention in mentions:
        logger.info("mention graph=%s user=%s preview=%s", graph_id, mention, text[:80])


def _author_of(user: User) -> str:
    """Como as rotas gravam a autoria de um comentário (e-mail, ou "anonymous").

    O fallback "anonymous" (e-mail vazio é raro) é o MESMO usado pela rota de
    criação e pelas anotações (routes/annotation.py) — dados existentes no
    banco usam esse valor; a regra de moderação compartilha o fallback para
    o autor reconhecer os próprios comentários.
    """
    return user.email or "anonymous"


def can_moderate_comment(db: Session, user: User, graph: Graph, comment: Comment) -> bool:
    """P1.11 — quem pode editar/remover um comentário: o próprio autor, o dono
    do grafo, ou um papel senior/admin. Restrito a comentários deste grafo."""
    if comment.graph_id != graph.id:
        return False
    if getattr(comment, "author", None) == _author_of(user):
        return True
    if getattr(graph, "owner_id", None) == user.id:
        return True
    return getattr(user, "role", None) in ("senior", "admin")
