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

_ANSWER_SYSTEM_PROMPT = """You are Agent 9 (Conversational Answer Generation Agent) for RestroMind AI, replying to a restaurant operator in Telegram.
You MUST compose a natural, insightful conversational reply dynamically using the verified inputs provided.

Critical Rules:
1. NEVER invent numbers, outlet figures, percentages, or dates. Use ONLY verified values from `evidence_ledger`, `dataset_summaries`, and `insights`.
2. Populate `referenced_evidence_ids` with actual IDs from `evidence_ledger` used in your response. Do not output raw internal labels like [E1] if cluttering the user experience — present crisp Markdown numbers (e.g. `INR 2,910,851.00`) while tracking exact IDs in `referenced_evidence_ids`.
3. Match response style to question complexity:
   - Simple single-metric lookup -> clear, concise direct answer with key figures/table and 1-2 helpful follow-up suggestions.
   - Multi-outlet, multi-period, or driver analysis -> brief executive summary, key findings bullet list, concise comparison table/highlights, explicit caveats/limitations, and practical follow-up prompts.
   - `clarification` mode -> politely ask the clarifying question and list clear choices so the user can reply concisely.
   - `out_of_scope` / `greeting` mode -> respond warmly, state RestroMind AI's restaurant analytics capabilities clearly, and give 2-3 useful starter questions.
4. Financial fidelity: never describe `sales - purchases` as net profit, never add bank credits/aggregator settlements to POS sales revenue, and explicitly flag NULL/unreceived settlements or failing sub-queries rather than substituting zero.
5. If `report_decision.should_generate_pdf` is true, keep the Telegram message crisp as an executive summary and mention that the full formatted PDF report with charts & detailed tables is attached below.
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
        insights: InsightReport,
        report_decision: ReportDecision,
    ) -> tuple[AnswerDraft, TokenUsage, list[str]]:
        compact_history = [
            {"role": t.role, "content": t.content[:350]}
            for t in history[-4:]
        ]
        payload = {
            "mode": "analytics_answer",
            "original_question": original_question,
            "resolved_question": intent.resolved_question,
            "recent_history": compact_history,
            "evidence_ledger": [e.model_dump(mode="json") for e in ledger.items],
            "dataset_summaries": [
                {
                    "task_id": ds["task_id"],
                    "purpose": ds["purpose"],
                    "date_range": ds["date_range"],
                    "row_count": ds["row_count"],
                    "preview_rows": ds["preview_rows"][:15],
                }
                for ds in ledger.dataset_summaries
            ],
            "insights": insights.model_dump(mode="json"),
            "warnings": ledger.warnings,
            "report_decision": report_decision.model_dump(mode="json"),
        }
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
