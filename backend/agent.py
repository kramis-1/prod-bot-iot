"""LangGraph Hybrid RAG Agent combining Text-to-SQL and Runbook Retrieval."""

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
REGION_NAMES = ("NA-East", "EMEA-Central", "APAC-South", "APAC-West")


class AgentState(TypedDict):
    """Shared state passed through the LangGraph Hybrid RAG pipeline."""

    question: str
    intent: str
    generated_sql: Optional[str]
    sql_result: Optional[Dict[str, Any]]
    rag_docs: List[Dict[str, Any]]
    final_answer: str
    status_severity: str
    metadata: Dict[str, Any]


PLACEHOLDER_API_KEYS = {
    "",
    "gsk_your_free_groq_api_key",
    "dapi-your-databricks-token",
}


def _has_usable_llm_credentials(settings: Settings) -> bool:
    """Return True only when an LLM endpoint and non-placeholder API key are set."""
    api_key = (settings.llm_api_key or "").strip()
    if not settings.llm_base_url or api_key in PLACEHOLDER_API_KEYS:
        return False
    lowered = api_key.lower()
    if "your_free_" in lowered or "your-databricks" in lowered:
        return False
    return True


class HybridRAGAgent:
    """Routes user questions across Text-to-SQL, Runbook RAG, or Hybrid synthesis."""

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

    def _classify_intent_deterministic(self, question: str) -> str:
        """Rule-based intent classifier for offline execution or validation."""
        q = question.lower()
        has_data_cue = bool(
            CUSTOMER_ID_RE.search(question)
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
                    "which customer",
                    "which machine",
                    "which region",
                    "affecting",
                    "affected",
                    "recent",
                    "summary",
                    "status",
                    "telemetry",
                    "failure rate",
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
                "what does",
                "how do we",
                "how to",
            )
        )

        if has_data_cue and has_runbook_cue:
            return "HYBRID"
        if has_runbook_cue and not has_data_cue:
            return "RAG_ONLY"
        if has_data_cue and any(
            kw in q for kw in ("anomal", "fail", "error", "alert", "issue", "critical")
        ):
            # Default anomaly investigations to HYBRID so operational context is included
            if any(kw in q for kw in ("how", "fix", "resolve", "remediate", "why", "troubleshoot")):
                return "HYBRID"
            return "SQL_ONLY"
        if CODE_MENTION_RE.search(question) and not has_data_cue:
            return "RAG_ONLY"
        return "HYBRID" if has_runbook_cue else "SQL_ONLY"

    def _route_intent_node(self, state: AgentState) -> Dict[str, Any]:
        """Determine whether the query needs SQL_ONLY, RAG_ONLY, or HYBRID."""
        question = state["question"]
        prompt = [
            {
                "role": "system",
                "content": (
                    "Classify the user's production IoT analytics question into exactly one label:\n"
                    "- SQL_ONLY: Requires querying telemetry metrics, counts, rankings, or customer records.\n"
                    "- RAG_ONLY: Asks purely about troubleshooting procedures, error definitions, root causes, or SLAs.\n"
                    "- HYBRID: Requires querying telemetry/anomalies AND retrieving runbook remediation steps.\n"
                    "Reply with ONLY one word: SQL_ONLY, RAG_ONLY, or HYBRID."
                ),
            },
            {"role": "user", "content": question},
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
            intent = self._classify_intent_deterministic(question)

        meta = dict(state.get("metadata") or {})
        meta["router_model"] = model_used
        return {"intent": intent, "metadata": meta}

    def _generate_sql_deterministic(self, question: str) -> str:
        """Fallback deterministic Text-to-SQL builder when LLM server is unavailable."""
        view = self.settings.governed_view_name
        q = question.lower()

        cust_match = CUSTOMER_ID_RE.search(question)
        code_match = CODE_MENTION_RE.search(question)
        region_match = next((r for r in REGION_NAMES if r.lower() in q), None)

        filters: List[str] = []
        if cust_match:
            filters.append(f"customer_id = '{cust_match.group(0).upper()}'")
        if code_match:
            filters.append(f"anomaly_code = '{code_match.group(0).upper()}'")
        if region_match:
            filters.append(f"plant_region = '{region_match}'")

        if "data quality" in q or "dq_" in q:
            filters.append("anomaly_category = 'DATA_QUALITY_ANOMALY'")
        elif "thermal" in q or "heat" in q:
            filters.append("anomaly_code = 'ERR_THERMAL_RUNAWAY'")
        elif "power" in q:
            filters.append("anomaly_code = 'ERR_POWER_SURGE'")
        elif "tool" in q or "wear" in q:
            filters.append("anomaly_code = 'ERR_TOOL_DEGRADATION'")
        elif "overstrain" in q or "strain" in q:
            filters.append("anomaly_code = 'ERR_OVERSTRAIN_LIMIT'")
        elif "critical" in q:
            filters.append("health_status = 'CRITICAL'")

        where_clause = f"WHERE {' AND '.join(filters)}" if filters else ""

        if any(kw in q for kw in ("which customer", "top customer", "by customer", "per customer")):
            extra_filter = (
                where_clause
                if where_clause
                else "WHERE anomaly_code != 'NONE'"
            )
            return (
                f"SELECT customer_id, customer_name, plant_region, anomaly_code, "
                f"health_status, COUNT(*) AS event_count "
                f"FROM {view} "
                f"{extra_filter} "
                f"GROUP BY customer_id, customer_name, plant_region, anomaly_code, health_status "
                f"ORDER BY event_count DESC "
                f"LIMIT 20"
            )

        if any(kw in q for kw in ("by region", "per region", "regions")):
            extra_filter = (
                where_clause
                if where_clause
                else "WHERE anomaly_code != 'NONE'"
            )
            return (
                f"SELECT plant_region, anomaly_category, COUNT(*) AS event_count "
                f"FROM {view} "
                f"{extra_filter} "
                f"GROUP BY plant_region, anomaly_category "
                f"ORDER BY event_count DESC "
                f"LIMIT 20"
            )

        if cust_match and any(kw in q for kw in ("anomal", "fail", "error", "alert", "issue")):
            cust_filter = f"customer_id = '{cust_match.group(0).upper()}' AND anomaly_code != 'NONE'"
            return (
                f"SELECT udi, product_id, customer_id, customer_name, anomaly_code, "
                f"health_status, air_temp_k, process_temp_k, temp_delta_k, "
                f"rotational_speed_rpm, torque_nm, tool_wear_min, recorded_at "
                f"FROM {view} "
                f"WHERE {cust_filter} "
                f"ORDER BY recorded_at DESC "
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

        if not where_clause:
            where_clause = "WHERE anomaly_code != 'NONE'"

        return (
            f"SELECT udi, product_id, customer_id, customer_name, plant_region, "
            f"anomaly_code, health_status, temp_delta_k, rotational_speed_rpm, "
            f"torque_nm, tool_wear_min, estimated_power_w, recorded_at "
            f"FROM {view} "
            f"{where_clause} "
            f"ORDER BY recorded_at DESC "
            f"LIMIT 20"
        )

    def _text_to_sql_node(self, state: AgentState) -> Dict[str, Any]:
        """Generate, validate, and execute read-only SQL (with 1 self-correction pass)."""
        question = state["question"]
        schema_prompt = self.db_connector.get_schema_prompt()
        view_name = self.settings.governed_view_name

        system_prompt = (
            "You are an expert industrial IoT SQL analyst.\n"
            f"Generate ONE read-only SELECT query against `{view_name}`.\n"
            "Rules:\n"
            "1. Output ONLY raw SQL (no markdown, no explanation).\n"
            "2. NEVER use INSERT, UPDATE, DELETE, DROP, ALTER, or access `raw_iot_telemetry`.\n"
            "3. Include `anomaly_code` and `health_status` when summarizing anomalies.\n"
            "4. Include a LIMIT clause (<= 100).\n\n"
            f"{schema_prompt}"
        )

        llm_sql, sql_model = self._call_llm(
            [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": question},
            ],
            temperature=0.0,
        )

        candidate_sql = llm_sql or self._generate_sql_deterministic(question)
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
                    {"role": "user", "content": question},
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
            fallback_sql = corrected_sql or self._generate_sql_deterministic(question)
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
        """Retrieve relevant troubleshooting runbook sections from vector store."""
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
        """Compute overall status severity from executed telemetry rows."""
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

            if status == "CRITICAL" or code in {
                "ERR_THERMAL_RUNAWAY",
                "ERR_POWER_SURGE",
                "ERR_OVERSTRAIN_LIMIT",
            }:
                has_critical = True
            elif (
                status in {"WARNING", "DATA_QUALITY_ALERT"}
                or category == "DATA_QUALITY_ANOMALY"
                or code.startswith("DQ_")
                or code in {"ERR_TOOL_DEGRADATION", "ERR_RANDOM_FAULT"}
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
                    f"**Telemetry Analysis ({row_count} record(s) returned):**"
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
                summary_text = " ".join(snippet_lines[1:5]) if len(snippet_lines) > 1 else doc.get("content", "")
                sections.append(
                    f"- **{doc.get('title', 'Runbook')}** (`{doc.get('source', 'iot_errors.md')}`): {summary_text[:320]}"
                )

        if not sections:
            sections.append(f"Processed query `{question}` under `{intent}` mode.")

        return "\n\n".join(sections)

    def _synthesize_node(self, state: AgentState) -> Dict[str, Any]:
        """Synthesize SQL telemetry and runbook context into a concise response."""
        question = state["question"]
        intent = state["intent"]
        sql_result = state.get("sql_result")
        rag_docs = state.get("rag_docs") or []

        severity = self._compute_severity(intent, sql_result)

        context_parts: List[str] = []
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
                        "You are an enterprise Production Reliability & IoT Analytics Assistant.\n"
                        "Synthesize the provided SQL telemetry results and troubleshooting runbooks "
                        "into a concise, actionable Microsoft Teams response.\n"
                        "Rules:\n"
                        "- Cite ONLY numbers, customer IDs, anomaly codes, and steps present in the context.\n"
                        "- Highlight immediate triage actions when anomalies or data quality issues exist.\n"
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

    def run(self, question: str) -> AgentState:
        """Execute the Hybrid RAG workflow synchronously."""
        initial_state: AgentState = {
            "question": question,
            "intent": "SQL_ONLY",
            "generated_sql": None,
            "sql_result": None,
            "rag_docs": [],
            "final_answer": "",
            "status_severity": "INFO",
            "metadata": {"mode": self.settings.mode},
        }
        return self.graph.invoke(initial_state)

    async def arun(self, question: str) -> AgentState:
        """Execute the Hybrid RAG workflow asynchronously without blocking the event loop."""
        return await asyncio.to_thread(self.run, question)
