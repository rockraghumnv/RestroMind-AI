"""Agents 4, 5, 6: SQL Generation, SQLGlot Validation, and Read-Only Execution wrappers."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import logging
import uuid
from typing import Any

from ..execution.exceptions import ReadOnlyExecutionError, SQLValidationError
from ..execution.models import ExecutionConfig, SQLValidationReport
from ..execution.readonly_executor import ReadOnlyPostgreSQLExecutor
from ..execution.sql_validator import SQLAstValidator
from ..generation.exceptions import SQLGenerationError
from ..generation.models import AnalyzedContext, QuestionAnalysis
from ..generation.question_analyzer import QuestionAnalyzer
from ..generation.sql_generator import SQLGenerator
from ..providers.base import LLMProvider, ProviderQuotaExhaustedError, TokenUsage
from .models import SQLTaskArtifact

logger = logging.getLogger(__name__)


class SQLGenerationAgent:
    """Agent 4: Reuses Stage 2 SQLGenerator across single or independent multi-query tasks."""

    def __init__(self, provider: LLMProvider, *, max_workers: int = 2) -> None:
        self._generator = SQLGenerator(provider)
        self._question_analyzer = QuestionAnalyzer()
        self._max_workers = max(1, min(max_workers, 2))

    def _generate_one(self, task: SQLTaskArtifact) -> tuple[SQLTaskArtifact, TokenUsage]:
        if task.status not in {"context_ready"}:
            return task, TokenUsage()

        analyzed_ctx = AnalyzedContext.model_validate(task.analyzed_context)
        q_analysis: QuestionAnalysis = analyzed_ctx.question_analysis

        try:
            gen_result = self._generator.generate(q_analysis, analyzed_ctx)
        except ProviderQuotaExhaustedError:
            raise
        except SQLGenerationError as exc:
            if isinstance(exc.__cause__, ProviderQuotaExhaustedError):
                raise exc.__cause__
            return (
                task.model_copy(
                    update={
                        "status": "validation_failed",
                        "error_message": str(exc),
                    }
                ),
                TokenUsage(),
            )

        usage_raw = gen_result.metadata.get("sql_llm_usage") or {}
        usage = TokenUsage.model_validate(usage_raw) if isinstance(usage_raw, dict) and usage_raw else TokenUsage()

        if gen_result.status != "success" or not gen_result.sql_query:
            return (
                task.model_copy(
                    update={
                        "status": "clarification_required",
                        "explanation": gen_result.explanation,
                        "warnings": list(gen_result.warnings),
                    }
                ),
                usage,
            )

        return (
            task.model_copy(
                update={
                    "status": "sql_generated",
                    "sql_query": gen_result.sql_query,
                    "parameters": dict(gen_result.parameters),
                    "explanation": gen_result.explanation,
                    "assumptions": list(gen_result.assumptions),
                    "warnings": list(gen_result.warnings),
                    "error_message": None,
                }
            ),
            usage,
        )

    def run_batch(self, tasks: list[SQLTaskArtifact]) -> tuple[list[SQLTaskArtifact], list[TokenUsage]]:
        pending_indices = [i for i, t in enumerate(tasks) if t.status == "context_ready"]
        if len(pending_indices) <= 1:
            updated = list(tasks)
            usages: list[TokenUsage] = []
            for idx in pending_indices:
                new_t, usage = self._generate_one(updated[idx])
                updated[idx] = new_t
                usages.append(usage)
            return updated, usages

        # Independent tasks run with bounded concurrency (<=2 workers for free-tier safety)
        updated = list(tasks)
        usages = []
        with ThreadPoolExecutor(max_workers=self._max_workers) as pool:
            futures = {idx: pool.submit(self._generate_one, updated[idx]) for idx in pending_indices}
            for idx, fut in futures.items():
                new_t, usage = fut.result()
                updated[idx] = new_t
                usages.append(usage)
        return updated, usages


class SQLValidationAgent:
    """Agent 5: Reuses SQLAstValidator strictly for every SQL task."""

    def __init__(self, validator: SQLAstValidator, config: ExecutionConfig) -> None:
        self._validator = validator
        self._config = config

    def run_batch(self, tasks: list[SQLTaskArtifact]) -> list[SQLTaskArtifact]:
        updated: list[SQLTaskArtifact] = []
        for task in tasks:
            if task.status not in {"sql_generated"} or not task.sql_query:
                updated.append(task)
                continue
            analyzed_ctx = AnalyzedContext.model_validate(task.analyzed_context)
            try:
                report = self._validator.validate(
                    task.sql_query,
                    parameters=task.parameters,
                    analyzed_context=analyzed_ctx,
                    config=self._config,
                )
                updated.append(
                    task.model_copy(
                        update={
                            "status": "validated",
                            "sql_query": report.normalized_sql,
                            "validation_report": report.model_dump(mode="json"),
                            "error_message": None,
                        }
                    )
                )
            except SQLValidationError as exc:
                updated.append(
                    task.model_copy(
                        update={
                            "status": "validation_failed",
                            "validation_report": None,
                            "error_message": f"SQLValidationError: {exc}",
                        }
                    )
                )
        return updated


class SQLExecutionAgent:
    """Agent 6: Executes ONLY SQLValidationReport-approved queries through ReadOnlyPostgreSQLExecutor."""

    def __init__(self, executor: ReadOnlyPostgreSQLExecutor) -> None:
        self._executor = executor

    def run_batch(
        self,
        tasks: list[SQLTaskArtifact],
        *,
        trusted_tenant_id: str,
    ) -> list[SQLTaskArtifact]:
        tenant_uuid = uuid.UUID(trusted_tenant_id)
        updated: list[SQLTaskArtifact] = []
        for task in tasks:
            if task.status != "validated" or not task.validation_report:
                updated.append(task)
                continue
            report = SQLValidationReport.model_validate(task.validation_report)
            try:
                exec_res = self._executor.execute(
                    report,
                    trusted_tenant_id=tenant_uuid,
                    parameters=task.parameters,
                )
            except ReadOnlyExecutionError as exc:
                updated.append(
                    task.model_copy(
                        update={
                            "status": "execution_failed",
                            "error_message": f"ReadOnlyExecutionError: {exc}",
                        }
                    )
                )
                continue

            if exec_res.status == "success":
                updated.append(
                    task.model_copy(
                        update={
                            "status": "executed",
                            "execution_result": exec_res.model_dump(mode="json"),
                            "error_message": None,
                        }
                    )
                )
            else:
                updated.append(
                    task.model_copy(
                        update={
                            "status": "execution_failed",
                            "execution_result": exec_res.model_dump(mode="json"),
                            "error_message": exec_res.error or "Execution failed.",
                        }
                    )
                )
        return updated
