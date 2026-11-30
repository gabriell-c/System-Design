from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

# R9 — teto do texto de comentário (422 pt-BR acima).
MAX_COMMENT_TEXT_CHARS = 2000


class CommentCreate(BaseModel):
    node_id: str | None = None
    # R9 — 422 pt-BR: o `max_length` documenta o teto; o validator before
    # garante a mensagem em pt-BR que o cliente vê no detail.
    text: str = Field(..., max_length=MAX_COMMENT_TEXT_CHARS)
    position_x: float | None = None
    position_y: float | None = None
    assignee: str | None = None
    mentions: list[str] = []
    # REST-only: ainda não há UI de reply (roadmap) — o campo só é
    # preenchido/retornado via API.
    thread_parent_id: str | None = None

    @field_validator("text", mode="before")
    @classmethod
    def _texto_dentro_do_teto(cls, value: object) -> object:
        if isinstance(value, str) and len(value) > MAX_COMMENT_TEXT_CHARS:
            raise ValueError(f"Texto deve ter no máximo {MAX_COMMENT_TEXT_CHARS} caracteres.")
        return value


class CommentUpdate(BaseModel):
    # Mesmo teto/422 pt-BR do create: PATCH não contorna o cap.
    text: str | None = Field(default=None, max_length=MAX_COMMENT_TEXT_CHARS)
    resolved: bool | None = None
    assignee: str | None = None

    @field_validator("text", mode="before")
    @classmethod
    def _texto_dentro_do_teto(cls, value: object) -> object:
        if isinstance(value, str) and len(value) > MAX_COMMENT_TEXT_CHARS:
            raise ValueError(f"Texto deve ter no máximo {MAX_COMMENT_TEXT_CHARS} caracteres.")
        return value


class CommentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    graph_id: str
    node_id: str | None
    text: str
    author: str
    position_x: float | None = None
    position_y: float | None = None
    resolved: bool = False
    assignee: str | None = None
    mentions: list[str] = []
    # REST-only: ainda não há UI de reply (roadmap) — o campo só é
    # preenchido/retornado via API.
    thread_parent_id: str | None = None
    created_at: datetime
