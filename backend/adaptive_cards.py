"""Microsoft Teams Adaptive Card v1.5 builder and plain-text fallback formatter."""

from __future__ import annotations

from typing import Any, Dict, List

SEVERITY_COLORS = {
    "CRITICAL": "Attention",
    "WARNING": "Warning",
    "HEALTHY": "Good",
    "INFO": "Accent",
}

SEVERITY_LABELS = {
    "CRITICAL": "CRITICAL ALERT",
    "WARNING": "WARNING / DATA QUALITY",
    "HEALTHY": "HEALTHY",
    "INFO": "RUNBOOK GUIDANCE",
}


def _extract_top_anomaly_codes(state: Dict[str, Any]) -> str:
    """Collect distinct non-NONE anomaly codes from SQL rows or RAG citations."""
    codes: List[str] = []
    sql_result = state.get("sql_result") or {}
    for row in sql_result.get("rows") or []:
        code = row.get("anomaly_code")
        if code and code != "NONE" and str(code) not in codes:
            codes.append(str(code))

    if not codes:
        for doc in state.get("rag_docs") or []:
            for code in doc.get("error_codes") or []:
                if code not in codes:
                    codes.append(str(code))

    return ", ".join(codes[:5]) if codes else "None"


def _build_sql_preview_table(sql_result: Dict[str, Any]) -> Dict[str, Any] | None:
    """Build an Adaptive Card Table element for up to 5 columns and 5 rows."""
    columns = (sql_result.get("columns") or [])[:5]
    rows = (sql_result.get("rows") or [])[:5]
    if not columns or not rows:
        return None

    table_columns = [{"width": 1} for _ in columns]
    header_cells = [
        {
            "type": "TableCell",
            "style": "emphasis",
            "items": [
                {
                    "type": "TextBlock",
                    "text": str(col),
                    "weight": "Bolder",
                    "size": "Small",
                    "wrap": True,
                }
            ],
        }
        for col in columns
    ]
    table_rows = [{"type": "TableRow", "cells": header_cells}]

    for row in rows:
        cells = [
            {
                "type": "TableCell",
                "items": [
                    {
                        "type": "TextBlock",
                        "text": str(row.get(col, "")) if row.get(col) is not None else "NULL",
                        "size": "Small",
                        "wrap": True,
                    }
                ],
            }
            for col in columns
        ]
        table_rows.append({"type": "TableRow", "cells": cells})

    return {
        "type": "Table",
        "firstRowAsHeader": True,
        "showGridLines": True,
        "columns": table_columns,
        "rows": table_rows,
    }


def build_adaptive_card(state: Dict[str, Any], mode: str = "LOCAL") -> Dict[str, Any]:
    """Generate a Microsoft Teams Adaptive Card (v1.5) for an agent result."""
    severity = str(state.get("status_severity", "INFO")).upper()
    color = SEVERITY_COLORS.get(severity, "Accent")
    severity_label = SEVERITY_LABELS.get(severity, severity)

    intent = state.get("intent", "HYBRID")
    sql_result = state.get("sql_result") or {}
    row_count = sql_result.get("row_count", 0) if sql_result else 0
    generated_sql = state.get("generated_sql") or sql_result.get("sql")
    rag_docs = state.get("rag_docs") or []
    metadata = state.get("metadata") or {}
    model_used = (
        metadata.get("synthesis_model")
        or metadata.get("sql_model")
        or metadata.get("router_model")
        or "N/A"
    )
    top_codes = _extract_top_anomaly_codes(state)

    body: List[Dict[str, Any]] = [
        {
            "type": "Container",
            "style": "emphasis",
            "bleed": True,
            "items": [
                {
                    "type": "ColumnSet",
                    "columns": [
                        {
                            "type": "Column",
                            "width": "stretch",
                            "items": [
                                {
                                    "type": "TextBlock",
                                    "text": "Smart Home IoT Fleet Analyst",
                                    "weight": "Bolder",
                                    "size": "Medium",
                                    "wrap": True,
                                },
                                {
                                    "type": "TextBlock",
                                    "text": f"Backend Mode: {mode} | Intent: {intent}",
                                    "isSubtle": True,
                                    "spacing": "None",
                                    "size": "Small",
                                    "wrap": True,
                                },
                            ],
                        },
                        {
                            "type": "Column",
                            "width": "auto",
                            "verticalContentAlignment": "Center",
                            "items": [
                                {
                                    "type": "TextBlock",
                                    "text": severity_label,
                                    "weight": "Bolder",
                                    "color": color,
                                    "horizontalAlignment": "Right",
                                }
                            ],
                        },
                    ],
                }
            ],
        },
        {
            "type": "TextBlock",
            "text": state.get("final_answer") or "No analysis produced.",
            "wrap": True,
            "spacing": "Medium",
        },
        {
            "type": "FactSet",
            "separator": True,
            "facts": [
                {"title": "Intent", "value": str(intent)},
                {"title": "Rows Returned", "value": str(row_count)},
                {"title": "Top Anomaly Codes", "value": top_codes},
                {"title": "Model Used", "value": str(model_used)},
            ],
        },
    ]

    preview_table = _build_sql_preview_table(sql_result)
    if preview_table:
        body.append(
            {
                "type": "TextBlock",
                "text": "Telemetry Preview (Top 5 Rows)",
                "weight": "Bolder",
                "size": "Small",
                "spacing": "Medium",
                "separator": True,
            }
        )
        body.append(preview_table)

    if rag_docs:
        citations_text = "\n".join(
            f"- **{doc.get('title', 'Runbook')}** (`{doc.get('source', 'iot_errors.md')}`)"
            for doc in rag_docs[:3]
        )
        body.append(
            {
                "type": "TextBlock",
                "text": "Runbook Citations",
                "weight": "Bolder",
                "size": "Small",
                "spacing": "Medium",
                "separator": True,
            }
        )
        body.append(
            {
                "type": "TextBlock",
                "text": citations_text,
                "wrap": True,
                "size": "Small",
            }
        )

    actions: List[Dict[str, Any]] = []
    if generated_sql:
        body.append(
            {
                "type": "Container",
                "id": "sql_code_container",
                "isVisible": False,
                "style": "emphasis",
                "separator": True,
                "items": [
                    {
                        "type": "TextBlock",
                        "text": "Executed Read-Only SQL",
                        "weight": "Bolder",
                        "size": "Small",
                    },
                    {
                        "type": "TextBlock",
                        "text": f"```sql\n{generated_sql}\n```",
                        "fontType": "Monospace",
                        "wrap": True,
                        "size": "Small",
                    },
                ],
            }
        )
        actions.append(
            {
                "type": "Action.ToggleVisibility",
                "title": "Toggle Executed SQL",
                "targetElements": ["sql_code_container"],
            }
        )

    card: Dict[str, Any] = {
        "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
        "type": "AdaptiveCard",
        "version": "1.5",
        "body": body,
    }
    if actions:
        card["actions"] = actions

    return card


def build_plain_text_fallback(state: Dict[str, Any]) -> str:
    """Format a clean Markdown plain-text fallback for non-card clients."""
    severity = str(state.get("status_severity", "INFO")).upper()
    intent = state.get("intent", "HYBRID")
    answer = state.get("final_answer") or "No response generated."
    parts = [f"[{severity} | {intent}]", answer]

    generated_sql = state.get("generated_sql")
    if generated_sql:
        parts.append(f"**Executed SQL:**\n```sql\n{generated_sql}\n```")

    rag_docs = state.get("rag_docs") or []
    if rag_docs:
        citations = ", ".join(
            f"{doc.get('title')} ({doc.get('source')})" for doc in rag_docs[:3]
        )
        parts.append(f"**Runbook Sources:** {citations}")

    return "\n\n".join(parts)
