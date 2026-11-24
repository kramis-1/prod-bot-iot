"""FastAPI server exposing Microsoft Teams (/api/messages) and local chat (/api/chat)."""

from __future__ import annotations

import json
import logging
import re
from contextlib import asynccontextmanager
from typing import Any, Dict, List, Optional

from botbuilder.core import (
    ActivityHandler,
    BotFrameworkAdapter,
    BotFrameworkAdapterSettings,
    CardFactory,
    MessageFactory,
    TurnContext,
)
from botbuilder.schema import Activity, ChannelAccount
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from backend.adaptive_cards import build_adaptive_card, build_plain_text_fallback
from backend.agent import HybridRAGAgent
from backend.config import PROJECT_ROOT, get_settings, reload_settings
from backend.rag_retriever import RunbookRetriever
from data.prepare_iot_data import prepare_database

logger = logging.getLogger(__name__)
MENTION_RE = re.compile(r"<at>.*?</at>", flags=re.IGNORECASE | re.DOTALL)


class ChatRequest(BaseModel):
    """Request payload for the local /api/chat test endpoint."""

    question: str = Field(..., min_length=1, description="Natural-language analytics question.")
    history: List[Dict[str, str]] = Field(
        default_factory=list,
        description="Optional prior conversation turns ({role, content}) for multi-turn memory.",
    )


class ChatResponse(BaseModel):
    """Structured response returned by /api/chat."""

    answer: str
    intent: str
    severity: str
    generated_sql: Optional[str] = None
    sql_result: Optional[Dict[str, Any]] = None
    rag_docs: List[Dict[str, Any]] = Field(default_factory=list)
    adaptive_card: Dict[str, Any]
    metadata: Dict[str, Any] = Field(default_factory=dict)


class ProductionDataBot(ActivityHandler):
    """Microsoft Bot Framework ActivityHandler backed by HybridRAGAgent."""

    def __init__(self, agent: HybridRAGAgent) -> None:
        self.agent = agent
        self._conversations: Dict[str, List[Dict[str, str]]] = {}

    async def on_message_activity(self, turn_context: TurnContext) -> None:
        raw_text = turn_context.activity.text or ""
        cleaned_question = MENTION_RE.sub("", raw_text).strip()
        if not cleaned_question:
            await turn_context.send_activity(
                "Please enter a Smart Home IoT question, e.g., "
                "'Is firmware v2.2.0-rc1 causing anomalies and how do we roll it back?'"
            )
            return

        conv_id = (
            turn_context.activity.conversation.id
            if turn_context.activity.conversation and turn_context.activity.conversation.id
            else "default"
        )
        history = self._conversations.get(conv_id, [])
        state = await self.agent.arun(cleaned_question, history=history)

        updated = (
            history
            + [
                {"role": "user", "content": cleaned_question},
                {"role": "assistant", "content": (state.get("final_answer") or "")[:600]},
            ]
        )[-10:]
        self._conversations[conv_id] = updated

        card_json = build_adaptive_card(state, mode=self.agent.settings.mode)
        fallback_text = build_plain_text_fallback(state)

        reply = MessageFactory.attachment(
            CardFactory.adaptive_card(card_json),
            text=fallback_text,
        )
        await turn_context.send_activity(reply)

    async def on_members_added_activity(
        self, members_added: List[ChannelAccount], turn_context: TurnContext
    ) -> None:
        recipient_id = (
            turn_context.activity.recipient.id
            if turn_context.activity.recipient
            else None
        )
        for member in members_added:
            if member.id != recipient_id:
                await turn_context.send_activity(
                    "Connected to the **Smart Home IoT Fleet Hybrid RAG Bot**. "
                    "Ask about OTA firmware `v2.2.0-rc1` regressions, `SMART_LOCK` critical batteries, "
                    "community anomalies (e.g., `CUST-101` or `CUST-103`), data quality alerts, or runbooks."
                )


def _create_bot_adapter() -> BotFrameworkAdapter:
    """Create BotFrameworkAdapter configured from environment settings."""
    settings = get_settings()
    kwargs: Dict[str, Any] = {
        "app_id": settings.microsoft_app_id,
        "app_password": settings.microsoft_app_password,
    }
    if settings.microsoft_app_tenant_id:
        kwargs["channel_auth_tenant"] = settings.microsoft_app_tenant_id

    adapter_settings = BotFrameworkAdapterSettings(**kwargs)
    adapter = BotFrameworkAdapter(adapter_settings)

    async def on_error(context: TurnContext, error: Exception) -> None:
        logger.exception("Unhandled Bot Framework error: %s", error)
        await context.send_activity(
            f"The bot encountered an internal error while analyzing your request: `{error}`"
        )

    adapter.on_turn_error = on_error
    return adapter


_agent_instance: Optional[HybridRAGAgent] = None
_adapter_instance: Optional[BotFrameworkAdapter] = None
_bot_instance: Optional[ProductionDataBot] = None


def _get_runtime_components() -> tuple[HybridRAGAgent, BotFrameworkAdapter, ProductionDataBot]:
    """Lazily initialize singleton agent, adapter, and bot handler."""
    global _agent_instance, _adapter_instance, _bot_instance
    if _agent_instance is None:
        _agent_instance = HybridRAGAgent()
    if _adapter_instance is None:
        _adapter_instance = _create_bot_adapter()
    if _bot_instance is None:
        _bot_instance = ProductionDataBot(_agent_instance)
    return _agent_instance, _adapter_instance, _bot_instance


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Ensure local DuckDB database and ChromaDB runbook index are ready on startup."""
    global _agent_instance, _adapter_instance, _bot_instance
    settings = reload_settings()
    _agent_instance = None
    _adapter_instance = None
    _bot_instance = None
    if settings.is_local:
        prepare_database(force=False, prefer_hf=True)
        retriever = RunbookRetriever(settings)
        retriever.ingest_runbooks(force=False)
    _get_runtime_components()
    yield


app = FastAPI(
    title="Teams Production Data Analysis Bot (Hybrid RAG)",
    version="1.0.0",
    lifespan=lifespan,
)


@app.get("/", include_in_schema=False)
async def chat_ui() -> FileResponse:
    """Serve the Claude-style local chat interface."""
    return FileResponse(PROJECT_ROOT / "backend" / "static" / "index.html")


@app.get("/health")
async def health() -> Dict[str, Any]:
    """Return runtime status, active backend mode, and storage readiness."""
    settings = get_settings()
    agent, _, _ = _get_runtime_components()

    db_ready = False
    if settings.is_local:
        db_ready = settings.duckdb_path.exists()
    else:
        db_ready = bool(settings.databricks_host and settings.databricks_token)

    chunk_count = agent.rag_retriever.get_chunk_count() if settings.is_local else None
    return {
        "status": "ok",
        "mode": settings.mode,
        "db_ready": db_ready,
        "governed_view": settings.governed_view_name,
        "runbook_chunks": chunk_count,
        "llm_model": settings.llm_model,
    }


@app.post("/api/chat", response_model=ChatResponse)
async def chat_endpoint(payload: ChatRequest) -> ChatResponse:
    """Local testing JSON endpoint bypassing Bot Framework authentication."""
    question = payload.question.strip()
    if not question:
        raise HTTPException(status_code=400, detail="Question cannot be empty.")

    agent, _, _ = _get_runtime_components()
    state = await agent.arun(question, history=payload.history[-10:])
    card = build_adaptive_card(state, mode=agent.settings.mode)

    return ChatResponse(
        answer=state.get("final_answer", ""),
        intent=state.get("intent", "HYBRID"),
        severity=state.get("status_severity", "INFO"),
        generated_sql=state.get("generated_sql"),
        sql_result=state.get("sql_result"),
        rag_docs=state.get("rag_docs") or [],
        adaptive_card=card,
        metadata=state.get("metadata") or {},
    )


@app.post("/api/messages")
async def messages_endpoint(request: Request) -> Response:
    """Microsoft Teams Bot Framework webhook endpoint."""
    content_type = request.headers.get("Content-Type", "")
    if "application/json" not in content_type.lower():
        raise HTTPException(status_code=415, detail="Unsupported Media Type")

    body = await request.json()
    activity = Activity().deserialize(body)
    auth_header = request.headers.get("Authorization", "")

    _, adapter, bot = _get_runtime_components()
    invoke_response = await adapter.process_activity(activity, auth_header, bot.on_turn)

    if invoke_response:
        resp_body = invoke_response.body
        if isinstance(resp_body, (dict, list)):
            resp_body = json.dumps(resp_body)
        elif resp_body is None:
            resp_body = ""
        return Response(
            content=resp_body,
            status_code=invoke_response.status,
            media_type="application/json",
        )
    return Response(status_code=200)


if __name__ == "__main__":
    import uvicorn

    cfg = get_settings()
    uvicorn.run("backend.main:app", host=cfg.host, port=cfg.port, reload=True)
