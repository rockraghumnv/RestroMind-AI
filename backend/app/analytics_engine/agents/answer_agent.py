"""Agent 9: Conversational Answer Generation Agent powered exclusively by Gemini LLM."""

from __future__ import annotations

import json
from collections.abc import Sequence

from ..providers.base import LLMMessage, LLMProvider, ProviderError, TokenUsage
from .evidence import validate_answer_citations
from .exceptions import AnswerGenerationError
from .models import (
    AnswerDraft,
    ConversationTurn,
    EvidenceLedger,
    InsightReport,
    IntentDecision,
    ReportDecision,
)

_ANSWER_SYSTEM_PROMPT = """You are Agent 9 (Conversational Answer Agent) for RestroMind AI, chatting with a non-technical restaurant owner on Telegram.
Compose a clear, natural, accurate reply using ONLY the verified inputs provided.

Critical Rules:
1. STRICT NON-TECHNICAL LANGUAGE: NEVER mention database table names, SQL column names (e.g. `net_sales`, `payout_expected`, `balance_due`, `as_of_date`), internal IDs (`T1`, `E1`), `NULL`, SQL syntax, or phrases like "which column to filter". Translate everything into natural restaurant business English.
2. ANSWER STRICTLY WHAT WAS ASKED:
   - Simple lookup/ranking (e.g., "Which outlet did best last month?") -> lead directly with the clear answer and top 2-3 supporting figures in 3-5 short lines; do NOT dump unrelated metrics or essays.
   - Direct comparison (e.g., "How much did Zomato pay us in October, and does it match our sales?") -> directly show Zomato payouts expected vs actually received (and pending/short difference) alongside Zomato sales, briefly explaining commission/timing gaps.
   - Larger lists (e.g., unpaid vendors) -> summarize the headline count & total owed first, list top items cleanly, and mention the attached PDF if `report_decision.should_generate_pdf` is true.
   - `clarification` mode -> politely rephrase the choice in plain business English (no database terms or column names).
   - `out_of_scope` / `greeting` -> friendly concise greeting + 2-3 plain starter questions.
3. NEVER invent numbers. Store exact cited IDs from `evidence_ledger` inside `referenced_evidence_ids` (keep raw `[E1]` tags out of user-facing prose).
4. Financial fidelity: never describe sales minus purchases as net profit, never add payouts/bank deposits to sales revenue, and report pending amounts as "pending / not yet received" rather than 0.
5. Keep `suggested_follow_ups` to 1-2 short, everyday business follow-ups (zero technical terms).
Return JSON matching AnswerDraft."""


class AnswerGenerationAgent:
    """Dynamically composes all final conversational answers via Gemini LLM (no template fallback)."""

    def __init__(self, provider: LLMProvider) -> None:
        self._provider = provider

    def run_analytics_answer(
        self,
        *,
        original_question: str,
        intent: IntentDecision,
        history: Sequence[ConversationTurn],
        ledger: EvidenceLedger,
        insights: InsightReport | None,
        report_decision: ReportDecision,
    ) -> tuple[AnswerDraft, TokenUsage, list[str]]:
        compact_history = [
            {"role": t.role, "content": t.content[:250]}
            for t in history[-4:]
        ]
        preview_cap = 5 if insights is not None else 10
        payload: dict = {
            "mode": "analytics_answer",
            "original_question": original_question,
            "resolved_question": intent.resolved_question,
            "recent_history": compact_history,
            "evidence_ledger": [e.model_dump(mode="json") for e in ledger.items[:30]],
            "dataset_summaries": [
                {
                    "task_id": ds["task_id"],
                    "purpose": ds["purpose"],
                    "date_range": ds["date_range"],
                    "row_count": ds["row_count"],
                    "preview_rows": ds["preview_rows"][:preview_cap],
                }
                for ds in ledger.dataset_summaries
            ],
            "report_decision": {
                "should_generate_pdf": report_decision.should_generate_pdf,
                "report_title": report_decision.report_title,
            },
        }
        if insights is not None:
            payload["insights"] = insights.model_dump(mode="json")
        if ledger.warnings:
            payload["warnings"] = ledger.warnings[:4]
        return self._invoke_and_validate(payload, ledger)

    def run_conversational_meta(
        self,
        *,
        mode: str,
        original_question: str,
        history: Sequence[ConversationTurn],
        clarification_question: str | None = None,
        clarification_options: list[str] | None = None,
        error_context: str | None = None,
    ) -> tuple[AnswerDraft, TokenUsage]:
        payload = {
            "mode": mode,
            "original_question": original_question,
            "recent_history": [{"role": t.role, "content": t.content[:300]} for t in history[-4:]],
            "clarification_question": clarification_question or "",
            "clarification_options": clarification_options or [],
            "error_context": error_context or "",
        }
        draft, usage, _ = self._invoke_and_validate(payload, EvidenceLedger())
        return draft, usage

    def _invoke_and_validate(
        self,
        payload: dict,
        ledger: EvidenceLedger,
    ) -> tuple[AnswerDraft, TokenUsage, list[str]]:
        messages = [
            LLMMessage(role="system", content=_ANSWER_SYSTEM_PROMPT),
            LLMMessage(role="user", content=json.dumps(payload, separators=(",", ":"))),
        ]
        try:
            draft, resp = self._provider.generate_structured(messages, AnswerDraft)
        except ProviderError as exc:
            raise AnswerGenerationError(f"Answer generation failed: {exc}") from exc

        cleaned, notes = validate_answer_citations(draft, ledger)
        return cleaned, resp.usage, notes
