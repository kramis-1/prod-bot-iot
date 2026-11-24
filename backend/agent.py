"""LangGraph Hybrid RAG Agent for Smart Home IoT Fleet Telemetry & Runbooks.

Supports multi-turn conversation memory, conditional routing across SQL_ONLY /
RAG_ONLY / HYBRID, 1-pass SQL self-correction, reasoning `<think>` tag cleanup,
multi-model fallback, and a deterministic offline engine.
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any, Dict, List, Optional, Tuple, TypedDict

from langgraph.graph import END, StateGraph
from openai import OpenAI

from backend.config import Settings, get_settings
from backend.db_connector import DatabaseConnector, SQLValidationError
from backend.rag_retriever import RunbookRetriever

logger = logging.getLogger(__name__)

CUSTOMER_ID_RE = re.compile(r"\bCUST-\d{3}\b", flags=re.IGNORECASE)
CODE_MENTION_RE = re.compile(r"\b(?:ERR|DQ)_[A-Z0-9_]+\b", flags=re.IGNORECASE)
FIRMWARE_RE = re.compile(r"\bv\d+\.\d+\.\d+(?:-[a-z0-9]+)?\b", flags=re.IGNORECASE)
REGION_NAMES = ("NA-East", "NA-West", "EMEA-Central", "APAC-South")

DEVICE_TYPE_ALIASES = {
    "SMART_THERMOSTAT": ("smart_thermostat", "thermostat", "hvac"),
    "SMART_LOCK": ("smart_lock", "smart lock", "locks", "lock", "deadbolt"),
    "SMART_PLUG": ("smart_plug", "smart plug", "plugs", "plug"),
    "AIR_QUALITY_SENSOR": ("air_quality_sensor", "air quality", "air sensor"),
    "SECURITY_CAMERA": ("security_camera", "camera", "cameras"),
    "ZIGBEE_HUB": ("zigbee_hub", "zigbee hub", "hubs", "hub"),
}

PLACEHOLDER_API_KEYS = {
    "",
    "gsk_your_free_groq_api_key",
    "dapi-your-databricks-token",
}


class AgentState(TypedDict):
    """Shared state passed through the LangGraph Hybrid RAG pipeline."""

    question: str
    history: List[Dict[str, str]]
    intent: str
    generated_sql: Optional[str]
    sql_result: Optional[Dict[str, Any]]
    rag_docs: List[Dict[str, Any]]
    final_answer: str
    status_severity: str
    metadata: Dict[str, Any]


def _has_usable_llm_credentials(settings: Settings) -> bool:
    """Return True only when an LLM endpoint and non-placeholder API key are set."""
    api_key = (settings.llm_api_key or "").strip()
    if not settings.llm_base_url or api_key in PLACEHOLDER_API_KEYS:
        return False
    lowered = api_key.lower()
    if "your_free_" in lowered or "your-databricks" in lowered:
        return False
    return True


def _format_history(history: Optional[List[Dict[str, str]]], max_messages: int = 6) -> str:
    """Format recent multi-turn conversation history into a concise context block."""
    if not history:
        return ""
    recent = history[-max_messages:]
    lines: List[str] = []
    for msg in recent:
        role = str(msg.get("role", "user")).strip().upper()
        content = str(msg.get("content", "")).strip()
        if content:
            lines.append(f"{role}: {content[:500]}")
    return "\n".join(lines)


def _extract_device_type(text: str) -> Optional[str]:
    """Identify a canonical Smart Home device_type mentioned in natural text."""
    lowered = text.lower()
    for canonical, aliases in DEVICE_TYPE_ALIASES.items():
        if any(alias in lowered for alias in aliases):
            return canonical
    return None


class HybridRAGAgent:
    """Routes Smart Home IoT questions across Text-to-SQL, Runbook RAG, or Hybrid."""

    def __init__(
        self,
        settings: Optional[Settings] = None,
        db_connector: Optional[DatabaseConnector] = None,
        rag_retriever: Optional[RunbookRetriever] = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.db_connector = db_connector or DatabaseConnector(self.settings)
        self.rag_retriever = rag_retriever or RunbookRetriever(self.settings)
        self.client: Optional[OpenAI] = None

        if _has_usable_llm_credentials(self.settings):
            self.client = OpenAI(
                base_url=self.settings.llm_base_url,
                api_key=self.settings.llm_api_key,
                timeout=30.0,
                max_retries=1,
            )

        self.graph = self._build_graph()

    def _call_llm(
        self, messages: List[Dict[str, str]], temperature: float = 0.0
    ) -> Tuple[Optional[str], str]:
        """Call primary model, retry fallback model on 429/400/404, or yield to fallback."""
        if self.client is None:
            return None, "deterministic-fallback"

        models_to_try = [self.settings.llm_model]
        if (
            self.settings.is_local
            and self.settings.llm_fallback_model
            and self.settings.llm_fallback_model != self.settings.llm_model
        ):
            models_to_try.append(self.settings.llm_fallback_model)

        for idx, model_name in enumerate(models_to_try):
            try:
                response = self.client.chat.completions.create(
                    model=model_name,
                    messages=messages,
                    temperature=temperature,
                )
                content = (response.choices[0].message.content or "").strip()
                content = re.sub(
                    r"<think>.*?</think>",
                    "",
                    content,
                    flags=re.DOTALL | re.IGNORECASE,
                ).strip()
                if content:
                    return content, model_name
            except Exception as exc:
                err_str = str(exc).lower()
                should_retry_fallback = any(
                    token in err_str
                    for token in (
                        "not found",
                        "404",
                        "429",
                        "400",
                        "rate limit",
                        "rate_limit",
                        "does not exist",
                        "decommissioned",
                    )
                )
                if idx == 0 and should_retry_fallback and len(models_to_try) > 1:
                    logger.warning(
                        "Primary model '%s' failed (%s); retrying fallback '%s'.",
                        model_name,
                        exc,
                        models_to_try[1],
                    )
                    continue
                logger.warning("LLM call failed (%s); using deterministic fallback.", exc)
                break

        return None, "deterministic-fallback"

    def _build_graph(self):
        """Construct and compile the 4-node LangGraph Hybrid RAG workflow."""
        workflow = StateGraph(AgentState)
        workflow.add_node("route_intent", self._route_intent_node)
        workflow.add_node("text_to_sql", self._text_to_sql_node)
        workflow.add_node("runbook_rag", self._runbook_rag_node)
        workflow.add_node("synthesize", self._synthesize_node)

        workflow.set_entry_point("route_intent")
        workflow.add_conditional_edges(
            "route_intent",
            lambda state: state["intent"],
            {
                "SQL_ONLY": "text_to_sql",
                "RAG_ONLY": "runbook_rag",
                "HYBRID": "text_to_sql",
            },
        )
        workflow.add_conditional_edges(
            "text_to_sql",
            lambda state: "runbook_rag" if state["intent"] == "HYBRID" else "synthesize",
            {
                "runbook_rag": "runbook_rag",
                "synthesize": "synthesize",
            },
        )
        workflow.add_edge("runbook_rag", "synthesize")
        workflow.add_edge("synthesize", END)
        return workflow.compile()

    def _classify_intent_deterministic(
        self, question: str, history: Optional[List[Dict[str, str]]] = None
    ) -> str:
        """Rule-based intent classifier for offline execution and evaluation."""
        q = question.lower()
        has_history_ref = bool(
            history
            and any(
                kw in q
                for kw in (
                    "that customer",
                    "same customer",
                    "that community",
                    "those devices",
                    "filter",
                    "only ",
                    "now check",
                    "now show",
                    "what about",
                )
            )
        )
        has_data_cue = bool(
            has_history_ref
            or CUSTOMER_ID_RE.search(question)
            or FIRMWARE_RE.search(question)
            or any(
                kw in q
                for kw in (
                    "count",
                    "how many",
                    "top",
                    "most",
                    "average",
                    "avg",
                    "list",
                    "show",
                    "find",
                    "which customer",
                    "which community",
                    "which device",
                    "which region",
                    "affecting",
                    "affected",
                    "recent",
                    "summary",
                    "status",
                    "telemetry",
                    "causing",
                    "impact",
                    "is firmware",
                    "active ",
                    "audit",
                    "senior living",
                    "skyline",
                )
            )
        )
        has_runbook_cue = any(
            kw in q
            for kw in (
                "fix",
                "resolve",
                "remediate",
                "remediation",
                "troubleshoot",
                "triage",
                "runbook",
                "cause",
                "why",
                "procedure",
                "sla",
                "escalat",
                "action",
                "rollback",
                "roll back",
                "what does",
                "how do we",
                "how to",
                "steps",
            )
        )

        if has_data_cue and has_runbook_cue:
            return "HYBRID"
        if has_runbook_cue and not has_data_cue:
            return "RAG_ONLY"
        if CODE_MENTION_RE.search(question) and not has_data_cue:
            return "RAG_ONLY"
        return "HYBRID" if has_runbook_cue else "SQL_ONLY"

    def _route_intent_node(self, state: AgentState) -> Dict[str, Any]:
        """Determine whether the query needs SQL_ONLY, RAG_ONLY, or HYBRID."""
        question = state["question"]
        history = state.get("history") or []
        history_block = _format_history(history, max_messages=4)
        user_msg = (
            f"Conversation History:\n{history_block}\n\nCurrent Question: {question}"
            if history_block
            else question
        )

        prompt = [
            {
                "role": "system",
                "content": (
                    "Classify the user's Smart Home IoT fleet question into exactly one label:\n"
                    "- SQL_ONLY: Requires querying telemetry metrics, counts, rankings, device lists, or follow-up filters.\n"
                    "- RAG_ONLY: Asks purely about troubleshooting procedures, error definitions, rollback steps, or SLAs without requesting live fleet numbers.\n"
                    "- HYBRID: Requires querying live telemetry/anomalies/firmware impact AND retrieving runbook remediation or rollback steps.\n"
                    "Reply with ONLY one word: SQL_ONLY, RAG_ONLY, or HYBRID."
                ),
            },
            {"role": "user", "content": user_msg},
        ]
        raw_reply, model_used = self._call_llm(prompt, temperature=0.0)
        intent = None
        if raw_reply:
            upper = raw_reply.strip().upper()
            for candidate in ("HYBRID", "RAG_ONLY", "SQL_ONLY"):
                if candidate in upper:
                    intent = candidate
                    break

        if intent is None:
            intent = self._classify_intent_deterministic(question, history=history)

        meta = dict(state.get("metadata") or {})
        meta["router_model"] = model_used
        meta["history_turns"] = len(history) // 2
        return {"intent": intent, "metadata": meta}

    def _generate_sql_deterministic(
        self, question: str, history: Optional[List[Dict[str, str]]] = None
    ) -> str:
        """Fallback deterministic Smart Home Text-to-SQL builder with history inheritance."""
        view = self.settings.governed_view_name
        q = question.lower()
        history_text = _format_history(history, max_messages=6)

        cust_match = CUSTOMER_ID_RE.search(question)
        if not cust_match and history_text:
            # Inherit customer_id from recent conversation on follow-up questions
            if any(
                cue in q
                for cue in (
                    "that customer",
                    "same customer",
                    "that community",
                    "only ",
                    "filter",
                    "now check",
                    "now show",
                    "their ",
                    "for them",
                )
            ):
                prior_custs = CUSTOMER_ID_RE.findall(history_text)
                if prior_custs:
                    cust_match = CUSTOMER_ID_RE.search(prior_custs[-1])

        if not cust_match and "senior living" in q:
            cust_match = CUSTOMER_ID_RE.search("CUST-103")
        elif not cust_match and "skyline" in q:
            cust_match = CUSTOMER_ID_RE.search("CUST-101")

        code_match = CODE_MENTION_RE.search(question)
        fw_match = FIRMWARE_RE.search(question)
        if not fw_match and history_text and ("that firmware" in q or "same firmware" in q):
            prior_fws = FIRMWARE_RE.findall(history_text)
            if prior_fws:
                fw_match = FIRMWARE_RE.search(prior_fws[-1])

        device_type = _extract_device_type(question)
        region_match = next((r for r in REGION_NAMES if r.lower() in q), None)

        filters: List[str] = []
        if cust_match:
            filters.append(f"customer_id = '{cust_match.group(0).upper()}'")
        if code_match:
            filters.append(f"anomaly_code = '{code_match.group(0).upper()}'")
        if fw_match:
            filters.append(f"firmware_version = '{fw_match.group(0).lower()}'")
        if device_type:
            filters.append(f"device_type = '{device_type}'")
        if region_match:
            filters.append(f"home_region = '{region_match}'")

        if "data quality" in q or "dq_" in q:
            filters.append("anomaly_category = 'DATA_QUALITY_ANOMALY'")
        elif "firmware" in q and not fw_match and not code_match:
            filters.append("anomaly_code = 'ERR_FIRMWARE_REGRESSION'")
        elif "overload" in q or "breaker" in q:
            filters.append("anomaly_code = 'ERR_POWER_OVERLOAD'")
        elif "hvac" in q or "thermal" in q or "freeze" in q:
            filters.append("anomaly_code = 'ERR_THERMAL_HVAC_FAULT'")
        elif "battery" in q or "lockout" in q:
            filters.append("anomaly_code = 'ERR_BATTERY_CRITICAL'")
        elif "mesh" in q or "signal" in q or "rssi" in q:
            filters.append("anomaly_code = 'ERR_MESH_SIGNAL_DROP'")
        elif "critical" in q:
            filters.append("health_status = 'CRITICAL'")

        where_clause = f"WHERE {' AND '.join(filters)}" if filters else ""

        if any(
            kw in q
            for kw in (
                "which customer",
                "top customer",
                "by customer",
                "per customer",
                "which community",
                "top communities",
            )
        ):
            extra_filter = (
                f"{where_clause} AND anomaly_code != 'NONE'"
                if where_clause and "anomaly_" not in where_clause and "health_status" not in where_clause
                else (where_clause or "WHERE anomaly_code != 'NONE'")
            )
            return (
                f"SELECT customer_id, customer_name, home_region, anomaly_code, "
                f"health_status, COUNT(*) AS event_count "
                f"FROM {view} "
                f"{extra_filter} "
                f"GROUP BY customer_id, customer_name, home_region, anomaly_code, health_status "
                f"ORDER BY event_count DESC "
                f"LIMIT 20"
            )

        if any(kw in q for kw in ("by region", "per region", "regions", "regional")):
            extra_filter = where_clause or "WHERE anomaly_code != 'NONE'"
            return (
                f"SELECT home_region, anomaly_category, health_status, COUNT(*) AS event_count "
                f"FROM {view} "
                f"{extra_filter} "
                f"GROUP BY home_region, anomaly_category, health_status "
                f"ORDER BY event_count DESC "
                f"LIMIT 20"
            )

        if fw_match and any(kw in q for kw in ("anomal", "caus", "impact", "latency", "reboot", "regress", "summary")):
            return (
                f"SELECT customer_id, customer_name, device_type, firmware_version, "
                f"anomaly_code, health_status, COUNT(*) AS event_count, "
                f"ROUND(AVG(latency_ms), 1) AS avg_latency_ms, "
                f"ROUND(AVG(reboot_count), 2) AS avg_reboots "
                f"FROM {view} "
                f"WHERE firmware_version = '{fw_match.group(0).lower()}' AND anomaly_code != 'NONE' "
                f"GROUP BY customer_id, customer_name, device_type, firmware_version, anomaly_code, health_status "
                f"ORDER BY event_count DESC "
                f"LIMIT 25"
            )

        if cust_match and not device_type and any(
            kw in q for kw in ("anomal", "fail", "error", "alert", "issue")
        ):
            return (
                f"SELECT anomaly_code, anomaly_category, device_type, health_status, "
                f"COUNT(*) AS event_count "
                f"FROM {view} "
                f"WHERE customer_id = '{cust_match.group(0).upper()}' AND anomaly_code != 'NONE' "
                f"GROUP BY anomaly_code, anomaly_category, device_type, health_status "
                f"ORDER BY event_count DESC "
                f"LIMIT 25"
            )

        if not filters and any(
            kw in q for kw in ("summary", "overview", "breakdown", "count", "how many", "anomal", "fail")
        ):
            return (
                f"SELECT anomaly_code, anomaly_category, health_status, COUNT(*) AS total_events "
                f"FROM {view} "
                f"WHERE anomaly_code != 'NONE' "
                f"GROUP BY anomaly_code, anomaly_category, health_status "
                f"ORDER BY total_events DESC "
                f"LIMIT 20"
            )

        if where_clause and "anomaly_" not in where_clause and "health_status" not in where_clause:
            where_clause = f"{where_clause} AND anomaly_code != 'NONE'"
        elif not where_clause:
            where_clause = "WHERE anomaly_code != 'NONE'"

        return (
            f"SELECT event_id, device_id, device_type, room_name, firmware_version, "
            f"customer_id, customer_name, home_region, anomaly_code, health_status, "
            f"battery_pct, power_watts, ambient_temp_c, latency_ms, rssi_dbm, recorded_at "
            f"FROM {view} "
            f"{where_clause} "
            f"ORDER BY recorded_at DESC "
            f"LIMIT 25"
        )

    def _text_to_sql_node(self, state: AgentState) -> Dict[str, Any]:
        """Generate, validate, and execute read-only SQL (with 1 self-correction pass)."""
        question = state["question"]
        history = state.get("history") or []
        history_block = _format_history(history, max_messages=6)
        schema_prompt = self.db_connector.get_schema_prompt()
        view_name = self.settings.governed_view_name

        system_prompt = (
            "You are an expert Smart Home IoT SQL analyst.\n"
            f"Generate ONE read-only SELECT query against `{view_name}`.\n"
            "Rules:\n"
            "1. Output ONLY raw SQL (no markdown, no explanation).\n"
            "2. NEVER use INSERT, UPDATE, DELETE, DROP, ALTER, or access `raw_iot_telemetry`.\n"
            "3. Resolve follow-up references (e.g., 'that customer', 'only smart locks') using Conversation History.\n"
            "4. Include `anomaly_code` and `health_status` when summarizing anomalies.\n"
            "5. Include a LIMIT clause (<= 100).\n\n"
            f"{schema_prompt}"
        )

        user_prompt = (
            f"Conversation History:\n{history_block}\n\nCurrent Question: {question}"
            if history_block
            else question
        )

        llm_sql, sql_model = self._call_llm(
            [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            temperature=0.0,
        )

        candidate_sql = llm_sql or self._generate_sql_deterministic(question, history=history)
        meta = dict(state.get("metadata") or {})
        meta["sql_model"] = sql_model

        try:
            result = self.db_connector.execute_query(candidate_sql)
            return {
                "generated_sql": result["sql"],
                "sql_result": result,
                "metadata": meta,
            }
        except (SQLValidationError, Exception) as first_err:
            logger.warning("Initial SQL execution failed (%s); attempting self-correction.", first_err)
            corrected_sql, fix_model = self._call_llm(
                [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                    {"role": "assistant", "content": candidate_sql},
                    {
                        "role": "user",
                        "content": (
                            f"That SQL failed with error: {first_err}\n"
                            "Fix the SQL query and return ONLY valid read-only SQL."
                        ),
                    },
                ],
                temperature=0.0,
            )
            fallback_sql = corrected_sql or self._generate_sql_deterministic(question, history=history)
            meta["sql_self_corrected"] = True
            meta["sql_model"] = fix_model

            try:
                result = self.db_connector.execute_query(fallback_sql)
                return {
                    "generated_sql": result["sql"],
                    "sql_result": result,
                    "metadata": meta,
                }
            except Exception as second_err:
                return {
                    "generated_sql": fallback_sql,
                    "sql_result": {
                        "sql": fallback_sql,
                        "columns": [],
                        "rows": [],
                        "row_count": 0,
                        "error": str(second_err),
                    },
                    "metadata": meta,
                }

    def _runbook_rag_node(self, state: AgentState) -> Dict[str, Any]:
        """Retrieve relevant Smart Home troubleshooting runbook sections."""
        rag_query = state["question"]
        sql_result = state.get("sql_result") or {}
        rows = sql_result.get("rows") or []

        discovered_codes: List[str] = []
        for row in rows:
            code = row.get("anomaly_code")
            if code and code != "NONE" and code not in discovered_codes:
                discovered_codes.append(str(code))

        if discovered_codes:
            rag_query = f"{rag_query} {' '.join(discovered_codes)}"

        docs = self.rag_retriever.retrieve(rag_query, top_k=3)
        return {"rag_docs": docs}

    @staticmethod
    def _compute_severity(
        intent: str, sql_result: Optional[Dict[str, Any]]
    ) -> str:
        """Compute overall status severity from executed Smart Home telemetry rows."""
        if not sql_result or sql_result.get("error"):
            return "INFO" if intent == "RAG_ONLY" else "WARNING"

        rows = sql_result.get("rows") or []
        if not rows:
            return "INFO" if intent == "RAG_ONLY" else "HEALTHY"

        has_critical = False
        has_warning = False
        for row in rows:
            status = str(row.get("health_status", "")).upper()
            code = str(row.get("anomaly_code", "")).upper()
            category = str(row.get("anomaly_category", "")).upper()
            dev_type = str(row.get("device_type", "")).upper()

            if (
                status == "CRITICAL"
                or code in {
                    "ERR_FIRMWARE_REGRESSION",
                    "ERR_POWER_OVERLOAD",
                    "ERR_THERMAL_HVAC_FAULT",
                }
                or (code == "ERR_BATTERY_CRITICAL" and dev_type == "SMART_LOCK")
            ):
                has_critical = True
            elif (
                status in {"WARNING", "DATA_QUALITY_ALERT"}
                or category == "DATA_QUALITY_ANOMALY"
                or code.startswith("DQ_")
                or code in {"ERR_BATTERY_CRITICAL", "ERR_MESH_SIGNAL_DROP"}
            ):
                has_warning = True

        if has_critical:
            return "CRITICAL"
        if has_warning:
            return "WARNING"
        return "HEALTHY"

    @staticmethod
    def _synthesize_deterministic(
        question: str,
        intent: str,
        sql_result: Optional[Dict[str, Any]],
        rag_docs: List[Dict[str, Any]],
    ) -> str:
        """Produce a structured markdown summary without requiring a live LLM."""
        sections: List[str] = []

        if sql_result:
            if sql_result.get("error"):
                sections.append(
                    f"**Database Query Issue:** `{sql_result['error']}`"
                )
            else:
                row_count = sql_result.get("row_count", 0)
                rows = sql_result.get("rows") or []
                sections.append(
                    f"**Smart Home Fleet Telemetry Analysis ({row_count} record(s) returned):**"
                )
                if rows:
                    preview_lines = []
                    for row in rows[:5]:
                        parts = [f"{k}=`{v}`" for k, v in list(row.items())[:6]]
                        preview_lines.append("- " + ", ".join(parts))
                    sections.append("\n".join(preview_lines))
                else:
                    sections.append("- No matching telemetry records found.")

        if rag_docs:
            sections.append("**Runbook Guidance & Remediation:**")
            for doc in rag_docs[:3]:
                snippet_lines = [
                    line.strip()
                    for line in doc.get("content", "").splitlines()
                    if line.strip()
                ]
                summary_text = (
                    " ".join(snippet_lines[1:5])
                    if len(snippet_lines) > 1
                    else doc.get("content", "")
                )
                sections.append(
                    f"- **{doc.get('title', 'Runbook')}** (`{doc.get('source', 'iot_errors.md')}`): {summary_text[:340]}"
                )

        if not sections:
            sections.append(f"Processed query `{question}` under `{intent}` mode.")

        return "\n\n".join(sections)

    def _synthesize_node(self, state: AgentState) -> Dict[str, Any]:
        """Synthesize SQL telemetry and runbook context into a concise response."""
        question = state["question"]
        history = state.get("history") or []
        history_block = _format_history(history, max_messages=4)
        intent = state["intent"]
        sql_result = state.get("sql_result")
        rag_docs = state.get("rag_docs") or []

        severity = self._compute_severity(intent, sql_result)

        context_parts: List[str] = []
        if history_block:
            context_parts.append(f"Recent Conversation:\n{history_block}")
        if sql_result:
            context_parts.append(
                f"SQL Executed: {sql_result.get('sql')}\n"
                f"Row Count: {sql_result.get('row_count', 0)}\n"
                f"Error: {sql_result.get('error')}\n"
                f"Top Rows: {(sql_result.get('rows') or [])[:10]}"
            )
        if rag_docs:
            rag_text = "\n\n".join(
                f"[{doc.get('title')}] ({doc.get('source')}):\n{doc.get('content')}"
                for doc in rag_docs
            )
            context_parts.append(f"Runbook Context:\n{rag_text}")

        llm_answer, synth_model = self._call_llm(
            [
                {
                    "role": "system",
                    "content": (
                        "You are an enterprise Smart Home IoT Fleet Operations Assistant.\n"
                        "Synthesize the provided SQL telemetry results and troubleshooting runbooks "
                        "into a concise, actionable response.\n"
                        "Rules:\n"
                        "- Cite ONLY numbers, customer IDs, firmware versions, device types, anomaly codes, and commands present in the context.\n"
                        "- Highlight immediate safety/OTA rollback actions and SLA timelines when critical faults or data quality issues exist.\n"
                        "- Keep formatting clean Markdown."
                    ),
                },
                {
                    "role": "user",
                    "content": f"Question: {question}\n\nIntent: {intent}\n\n"
                    + "\n\n---\n\n".join(context_parts),
                },
            ],
            temperature=0.1,
        )

        final_answer = llm_answer or self._synthesize_deterministic(
            question, intent, sql_result, rag_docs
        )

        meta = dict(state.get("metadata") or {})
        meta["synthesis_model"] = synth_model
        meta["mode"] = self.settings.mode

        return {
            "final_answer": final_answer,
            "status_severity": severity,
            "metadata": meta,
        }

    def run(
        self, question: str, history: Optional[List[Dict[str, str]]] = None
    ) -> AgentState:
        """Execute the Hybrid RAG workflow synchronously."""
        clean_history = list(history or [])[-10:]
        initial_state: AgentState = {
            "question": question,
            "history": clean_history,
            "intent": "SQL_ONLY",
            "generated_sql": None,
            "sql_result": None,
            "rag_docs": [],
            "final_answer": "",
            "status_severity": "INFO",
            "metadata": {"mode": self.settings.mode},
        }
        return self.graph.invoke(initial_state)

    async def arun(
        self, question: str, history: Optional[List[Dict[str, str]]] = None
    ) -> AgentState:
        """Execute the Hybrid RAG workflow asynchronously without blocking the event loop."""
        return await asyncio.to_thread(self.run, question, history)
