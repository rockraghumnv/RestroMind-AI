"""SQL Repair Agent: fixes SQL validation or recoverable PostgreSQL execution errors."""

from __future__ import annotations

import json

from ..generation.models import AnalyzedContext
from ..generation.prompts import SQL_GENERATION_SYSTEM_PROMPT, build_sql_generation_messages
from ..providers.base import LLMMessage, LLMProvider, ProviderError, TokenUsage
from .exceptions import SQLRepairError
from .models import SQLRepairDraft, SQLTaskArtifact

_REPAIR_SYSTEM_PROMPT = (
    SQL_GENERATION_SYSTEM_PROMPT
    + "\n\nAdditional Repair Rules:\n"
    "- Diagnose the exact validator or PostgreSQL error message cleanly.\n"
    "- Keep EVERY tenant-owned table/CTE filtered with `tenant_id = :tenant_id` in top-level WHERE or INNER JOIN ON.\n"
    "- Never put `'tenant_id'` inside `parameters`.\n"
    "- Always use exact column/table names from Context JSON (e.g. `outlet_name`, `invoice_date`, `payout_expected`).\n"
    "Return JSON matching SQLRepairDraft."
)


class SQLRepairAgent:
    """Repairs failing SQL statements cleanly before re-entering SQLGlot validation."""

    def __init__(self, provider: LLMProvider) -> None:
        self._provider = provider

    def repair_task(self, task: SQLTaskArtifact) -> tuple[SQLTaskArtifact, TokenUsage]:
        analyzed_ctx = AnalyzedContext.model_validate(task.analyzed_context)
        base_msgs = build_sql_generation_messages(
            task.sub_question,
            analyzed_ctx.question_analysis,
            analyzed_ctx,
        )
        repair_payload = {
            "base_context": json.loads(base_msgs[1].content),
            "failed_sql": task.sql_query or "",
            "failed_parameters": task.parameters,
            "error_message": task.error_message or "Unknown SQL error",
            "attempt_number": task.repair_attempts + 1,
        }
        messages = [
            LLMMessage(role="system", content=_REPAIR_SYSTEM_PROMPT),
            LLMMessage(role="user", content=json.dumps(repair_payload, separators=(",", ":"))),
        ]
        try:
            draft, resp = self._provider.generate_structured(messages, SQLRepairDraft)
        except ProviderError as exc:
            raise SQLRepairError(f"SQL repair failed: {exc}") from exc

        cleaned_params = {k: v for k, v in draft.parameters.items() if k != "tenant_id"}
        notes = [*task.repair_notes, f"Attempt {task.repair_attempts + 1}: {draft.fix_summary}"]
        updated = task.model_copy(
            update={
                "status": "sql_generated",
                "sql_query": draft.sql_query.strip().rstrip(";"),
                "parameters": cleaned_params,
                "error_message": None,
                "repair_attempts": task.repair_attempts + 1,
                "repair_notes": notes,
            }
        )
        return updated, resp.usage
