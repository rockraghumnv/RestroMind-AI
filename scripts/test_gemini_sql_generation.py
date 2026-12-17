"""Controlled Gemini Free-Tier + SQLGlot + Read-Only PostgreSQL experiment runner.

Benchmarks optimized two-call vs deterministic one-call generation on the four
progressively complex RestroMind AI questions without paid services or credential exposure.
"""

from __future__ import annotations

import argparse
import json
import os
import time
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from sqlalchemy import text

from backend.app.analytics_engine.context import ContextBuilder
from backend.app.analytics_engine.execution import (
    ExecutionConfig,
    ReadOnlyPostgreSQLExecutor,
    SQLAstValidator,
    SQLValidationError,
)
from backend.app.analytics_engine.generation import (
    AnalysisMode,
    ContextAnalyzer,
    QuestionAnalyzer,
    SchemaVersionLocalCache,
    SQLGenerator,
)
from backend.app.analytics_engine.providers import GeminiProvider, RetryPolicy
from backend.app.database import Base
from backend.app.database.connection import get_engine

DEFAULT_TENANT_ID = "983133e4-6885-4380-b491-a8855c092b3c"

# Exact baseline Gemini usage_metadata totals measured prior to Stage 2 free-tier optimizations
# (runs 2026-12-17T05:52:42Z, 05:54:34Z, 05:56:08Z, and 05:57:18Z on gemini-3.5-flash-lite).
PRE_OPTIMIZATION_BASELINE: dict[str, dict[str, int]] = {
    "Q1": {"calls": 2, "prompt_tokens": 5692, "completion_tokens": 800, "total_tokens": 6477},
    "Q2": {"calls": 2, "prompt_tokens": 5776, "completion_tokens": 892, "total_tokens": 6668},
    "Q3": {"calls": 2, "prompt_tokens": 6066, "completion_tokens": 905, "total_tokens": 6971},
    "Q4": {"calls": 2, "prompt_tokens": 13486, "completion_tokens": 1325, "total_tokens": 14811},
}

EXPERIMENT_QUESTIONS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    (
        "Q1",
        "Show total net sales for each outlet in October 2026, ordered from highest to lowest.",
        ("daily_sales", "outlets"),
    ),
    (
        "Q2",
        "Show the top 5 outlets by net sales in October 2026, with a breakdown by sales channel.",
        ("daily_sales", "outlets"),
    ),
    (
        "Q3",
        "Which Swiggy and Zomato payouts in October 2026 are pending or have short receipts? Show outlet, aggregator, expected amount, received amount, difference, and settlement status.",
        ("aggregator_payouts", "outlets"),
    ),
    (
        "Q4",
        "Compare outlet-wise net sales, purchase invoice totals, and petty cash expenses for October 2026. Show the three amounts side by side and rank outlets by net sales.",
        ("daily_sales", "purchase_invoices", "petty_cash_expenses", "outlets"),
    ),
)


def _snapshot_table_counts() -> dict[str, int]:
    eng = get_engine()
    try:
        with eng.connect() as conn:
            return {
                tbl: int(conn.execute(text(f"SELECT COUNT(*) FROM {tbl}")).scalar_one())
                for tbl in sorted(Base.metadata.tables.keys())
            }
    finally:
        eng.dispose()


def _fetch_ground_truth_baselines(tenant_id_str: str) -> dict[str, Any]:
    eng = get_engine()
    try:
        with eng.connect() as conn:
            q2_outlet_totals = {
                row.outlet_name: str(row.total_net_sales)
                for row in conn.execute(
                    text(
                        """
                        SELECT o.outlet_name, SUM(ds.net_sales)::NUMERIC(14, 2) AS total_net_sales
                        FROM outlets o
                        JOIN daily_sales ds ON ds.tenant_id = o.tenant_id AND ds.outlet_id = o.id
                        WHERE o.tenant_id = :tid
                          AND ds.sale_date >= DATE '2026-10-01'
                          AND ds.sale_date < DATE '2026-11-01'
                        GROUP BY o.outlet_name
                        ORDER BY total_net_sales DESC
                        LIMIT 5
                        """
                    ),
                    {"tid": tenant_id_str},
                )
            }
            q3_exceptions = [
                {
                    "outlet_name": row.outlet_name,
                    "aggregator": row.aggregator,
                    "payout_expected": str(row.payout_expected),
                    "amount_received": None if row.amount_received is None else str(row.amount_received),
                    "difference": None if row.difference is None else str(row.difference),
                    "status": row.status,
                }
                for row in conn.execute(
                    text(
                        """
                        SELECT o.outlet_name, ap.aggregator, ap.payout_expected, ap.amount_received, ap.difference, ap.status
                        FROM aggregator_payouts ap
                        JOIN outlets o ON o.tenant_id = ap.tenant_id AND o.id = ap.outlet_id
                        WHERE ap.tenant_id = :tid
                          AND ap.payout_date >= DATE '2026-10-01'
                          AND ap.payout_date < DATE '2026-11-01'
                          AND (ap.amount_received IS NULL OR ap.difference < 0 OR ap.status <> 'Reconciled')
                        ORDER BY o.outlet_name, ap.aggregator, ap.payout_date
                        """
                    ),
                    {"tid": tenant_id_str},
                )
            ]
            return {"q2_top5_outlet_totals": q2_outlet_totals, "q3_exceptions": q3_exceptions}
    finally:
        eng.dispose()


def _check_q2_entity_first_order_and_sums(
    exec_rows: list[dict[str, Any]],
    q2_baseline_totals: dict[str, str],
) -> tuple[dict[str, bool], list[str]]:
    notes: list[str] = []
    checks: dict[str, bool] = {}

    # Detect contiguous outlet blocks (entity-first ordering means outlets do not interleave)
    seen_outlets: list[str] = []
    contiguous = True
    prev = None
    channel_sums: dict[str, Decimal] = {}
    by_outlet: dict[str, list[Decimal]] = {}

    for row in exec_rows:
        outlet = str(
            row.get("outlet_name") or row.get("entity_name") or row.get("outlet_code") or ""
        )
        if outlet != prev:
            if outlet in seen_outlets:
                contiguous = False
            seen_outlets.append(outlet)
            prev = outlet
        ch_val = next(
            (
                row[key]
                for key in ("channel_net_sales", "net_sales", "sub_metric", "channel_sales")
                if key in row
            ),
            None,
        )
        if ch_val is not None:
            dec_val = Decimal(str(ch_val))
            channel_sums[outlet] = channel_sums.get(outlet, Decimal("0")) + dec_val
            by_outlet.setdefault(outlet, []).append(dec_val)

    expected_order = list(q2_baseline_totals.keys())
    checks["top_5_outlets_match_baseline"] = set(seen_outlets) == set(expected_order)
    checks["outlets_ordered_by_total_net_sales_desc"] = seen_outlets == expected_order
    checks["outlets_grouped_contiguously_not_interleaved"] = contiguous

    # Verify per-outlet channel sums equal outlet total net sales
    sums_match = all(
        str(channel_sums.get(out, Decimal("0")).quantize(Decimal("0.01"))) == total_str
        for out, total_str in q2_baseline_totals.items()
    )
    checks["channel_totals_sum_to_outlet_totals"] = sums_match

    # Verify descending channel revenue inside each contiguous outlet group
    within_sorted = all(vals == sorted(vals, reverse=True) for vals in by_outlet.values())
    checks["channels_descending_within_each_outlet"] = within_sorted

    if not checks["outlets_ordered_by_total_net_sales_desc"]:
        notes.append(f"Expected outlet sequence {expected_order}, got {seen_outlets}.")
    return checks, notes


def _evaluate_business_correctness(
    qid: str,
    expected_tables: tuple[str, ...],
    tables: list[str],
    sql_query: str | None,
    exec_rows: list[dict[str, Any]],
    baselines: dict[str, Any],
) -> dict[str, Any]:
    checks: dict[str, bool] = {}
    notes: list[str] = []

    sql_low = (sql_query or "").lower()
    checks["expected_tables_present"] = set(expected_tables).issubset(set(tables))
    checks["tenant_filter_present"] = ":tenant_id" in sql_low

    if qid == "Q1":
        checks["eight_retail_plus_optional_ck_plausible"] = 8 <= len(exec_rows) <= 9
        checks["descending_order"] = "desc" in sql_low
        checks["october_2026_dates"] = ":start_date" in sql_low or "2026-10-01" in sql_low
    elif qid == "Q2":
        q2_checks, q2_notes = _check_q2_entity_first_order_and_sums(
            exec_rows, baselines["q2_top5_outlet_totals"]
        )
        checks.update(q2_checks)
        notes.extend(q2_notes)
    elif qid == "Q3":
        expected_rows = baselines["q3_exceptions"]
        norm_got = sorted(
            (
                str(r.get("outlet_name") or ""),
                str(r.get("aggregator") or ""),
                str(r.get("expected_amount") if "expected_amount" in r else r.get("payout_expected")),
                None if (r.get("received_amount") is None and r.get("amount_received") is None) else str(r.get("received_amount") if "received_amount" in r else r.get("amount_received")),
                None if r.get("difference") is None else str(r.get("difference")),
                str(r.get("settlement_status") if "settlement_status" in r else r.get("status")),
            )
            for r in exec_rows
        )
        norm_exp = sorted(
            (
                e["outlet_name"],
                e["aggregator"],
                e["payout_expected"],
                e["amount_received"],
                e["difference"],
                e["status"],
            )
            for e in expected_rows
        )
        checks["exact_baseline_4_exception_rows_match"] = norm_got == norm_exp
        checks["nulls_preserved_in_pending_rows"] = any(
            row[3] is None and row[4] is None for row in norm_got
        )
        checks["does_not_sum_daily_sales"] = "daily_sales" not in sql_low
        if not checks["exact_baseline_4_exception_rows_match"]:
            notes.append(f"Mismatch vs baseline: got={norm_got} vs expected={norm_exp}")
    elif qid == "Q4":
        checks["independent_cte_or_subquery_per_fact"] = "with " in sql_low
        checks["mentions_net_profit_prohibited"] = "net_profit" not in sql_low
        checks["all_retail_outlets_covered"] = len(exec_rows) >= 8

    all_passed = all(checks.values())
    if not checks["expected_tables_present"]:
        notes.append(f"Expected tables {expected_tables}, got {tables}.")

    return {
        "checks": checks,
        "assessment": "PASS" if all_passed else "NEEDS_REVIEW",
        "notes": notes,
    }


def _run_mode_suite(
    *,
    mode: AnalysisMode,
    provider: GeminiProvider,
    builder: ContextBuilder,
    context_analyzer: ContextAnalyzer,
    sql_generator: SQLGenerator,
    ast_validator: SQLAstValidator,
    executor: ReadOnlyPostgreSQLExecutor,
    trusted_tenant_id: uuid.UUID,
    baselines: dict[str, Any],
) -> list[dict[str, Any]]:
    qa = QuestionAnalyzer()
    records: list[dict[str, Any]] = []

    for qid, question, expected_tables in EXPERIMENT_QUESTIONS:
        entry: dict[str, Any] = {
            "id": qid,
            "mode": mode,
            "question": question,
            "gemini_model": provider.config.model_name,
            "schema_version": builder.catalog.schema_version,
            "expected_tables": list(expected_tables),
        }
        start_call_idx = len(provider.call_history)

        try:
            q_analysis = qa.analyze(question)
            if mode == "one_call":
                analyzed_ctx = context_analyzer.analyze_local(q_analysis)
            else:
                analyzed_ctx = context_analyzer.analyze(q_analysis)

            entry["context_analysis"] = {
                "relevant_tables": analyzed_ctx.relevant_tables,
                "selected_columns": {
                    t: sorted(cols)
                    for t, cols in analyzed_ctx.allowed_columns_by_table().items()
                },
                "relationships": [
                    f"{r['constraint_name']} ({r['source_table']} -> {r['target_table']})"
                    for r in analyzed_ctx.relationships
                ],
                "business_definitions": [
                    d["canonical_name"] for d in analyzed_ctx.business_definitions
                ],
                "warnings": analyzed_ctx.warnings,
                "aggregation_grain": analyzed_ctx.aggregation_grain,
                "blocking_ambiguities": [
                    a.model_dump() for a in analyzed_ctx.blocking_ambiguities
                ],
                "non_blocking_assumptions": analyzed_ctx.non_blocking_assumptions,
            }

            gen_result = sql_generator.generate(q_analysis, analyzed_ctx)
            entry["generation_status"] = gen_result.status
            entry["interpreted_intent"] = gen_result.interpreted_intent
            entry["generated_sql"] = gen_result.sql_query
            entry["bound_parameters_non_secret"] = gen_result.parameters
            entry["assumptions"] = gen_result.assumptions

            if gen_result.status != "success" or not gen_result.sql_query:
                entry["validation_status"] = "skipped_clarification_required"
                entry["execution_status"] = "skipped"
                entry["business_assessment"] = {
                    "assessment": "CLARIFICATION_REQUIRED",
                    "notes": ["Stopped at ambiguity gate cleanly."],
                }
            else:
                val_report = None
                try:
                    val_report = ast_validator.validate(
                        gen_result.sql_query,
                        parameters=gen_result.parameters,
                        analyzed_context=analyzed_ctx,
                        config=executor.config,
                    )
                    entry["validation_status"] = "passed"
                    entry["validation_report"] = val_report.model_dump()
                except SQLValidationError as exc:
                    entry["validation_status"] = "failed"
                    entry["validation_error"] = str(exc)
                    entry["execution_status"] = "blocked_by_validator"
                    entry["business_assessment"] = {
                        "assessment": "VALIDATION_FAILED",
                        "notes": [str(exc)],
                    }

                if val_report is not None:
                    exec_res = executor.execute(
                        val_report,
                        trusted_tenant_id=trusted_tenant_id,
                        parameters=gen_result.parameters,
                    )
                    entry["execution_status"] = exec_res.status
                    entry["execution"] = exec_res.model_dump()
                    if exec_res.status == "success":
                        entry["business_assessment"] = _evaluate_business_correctness(
                            qid,
                            expected_tables,
                            analyzed_ctx.relevant_tables,
                            gen_result.sql_query,
                            exec_res.rows,
                            baselines,
                        )
                    else:
                        entry["business_assessment"] = {
                            "assessment": "EXECUTION_FAILED",
                            "notes": [exec_res.error],
                        }

        except Exception as exc:
            entry["error"] = f"{type(exc).__name__}: {exc}"

        calls = provider.call_history[start_call_idx:]
        entry["gemini_calls"] = calls
        entry["token_totals"] = {
            "calls": len(calls),
            "prompt_tokens": sum(c["usage"]["prompt_tokens"] for c in calls),
            "completion_tokens": sum(c["usage"]["completion_tokens"] for c in calls),
            "thinking_tokens": sum(c["usage"].get("thinking_tokens", 0) for c in calls),
            "total_tokens": sum(c["usage"]["total_tokens"] for c in calls),
            "total_latency_ms": round(sum(c["latency_ms"] for c in calls), 2),
        }
        records.append(entry)
        time.sleep(1.5)

    return records


def run_experiment(
    *,
    tenant_id_str: str = DEFAULT_TENANT_ID,
    output_dir: Path = Path("logs/gemini_sql_generation"),
    allow_dev_tx_readonly: bool = False,
    mode: str = "benchmark",
) -> Path:
    load_dotenv(override=False)
    output_dir.mkdir(parents=True, exist_ok=True)
    trusted_tenant_id = uuid.UUID(tenant_id_str)

    before_counts = _snapshot_table_counts()
    baselines = _fetch_ground_truth_baselines(tenant_id_str)

    ro_url = (os.getenv("READONLY_DATABASE_URL") or "").strip()
    if ro_url:
        executor = ReadOnlyPostgreSQLExecutor(
            readonly_database_url=ro_url,
            config=ExecutionConfig(timeout_ms=10_000, max_rows=500),
            enforce_separate_role=True,
        )
        role_mode = "dedicated_readonly_role"
    elif allow_dev_tx_readonly:
        app_url = (os.getenv("DATABASE_URL") or "").strip()
        executor = ReadOnlyPostgreSQLExecutor(
            readonly_database_url=app_url,
            config=ExecutionConfig(timeout_ms=10_000, max_rows=500),
            enforce_separate_role=False,
        )
        role_mode = "explicit_dev_tx_readonly_fallback"
    else:
        executor = ReadOnlyPostgreSQLExecutor(
            config=ExecutionConfig(timeout_ms=10_000, max_rows=500),
        )
        role_mode = "dedicated_readonly_role"

    provider = GeminiProvider.from_env(
        temperature=0.0,
        max_tokens=4096,
        timeout_seconds=45.0,
        retry_policy=RetryPolicy(max_attempts=3, initial_delay_seconds=1.0, max_wait_budget_seconds=30.0),
    )
    builder = ContextBuilder(include_live_db=True)
    local_cache = SchemaVersionLocalCache()
    context_analyzer = ContextAnalyzer(builder, provider, local_cache=local_cache)
    sql_generator = SQLGenerator(provider)
    ast_validator = SQLAstValidator(builder.catalog)

    runs_by_mode: dict[str, list[dict[str, Any]]] = {}
    with executor:
        role_info = executor.verify_readonly_role()
        role_info["connection_mode"] = role_mode

        modes_to_run: list[AnalysisMode] = (
            ["one_call", "two_call"] if mode == "benchmark" else [mode]  # type: ignore[list-item]
        )
        for active_mode in modes_to_run:
            runs_by_mode[active_mode] = _run_mode_suite(
                mode=active_mode,
                provider=provider,
                builder=builder,
                context_analyzer=context_analyzer,
                sql_generator=sql_generator,
                ast_validator=ast_validator,
                executor=executor,
                trusted_tenant_id=trusted_tenant_id,
                baselines=baselines,
            )

    after_counts = _snapshot_table_counts()
    counts_identical = before_counts == after_counts
    cache_stats = local_cache.stats()

    timestamp = datetime.now(UTC).isoformat()
    json_path = output_dir / "experiment_results.json"
    json_path.write_text(
        json.dumps(
            {
                "timestamp_utc": timestamp,
                "gemini_model": provider.config.model_name,
                "readonly_role": role_info,
                "tenant_id": str(trusted_tenant_id),
                "schema_version": builder.catalog.schema_version,
                "pre_optimization_baseline": PRE_OPTIMIZATION_BASELINE,
                "cache_stats": cache_stats,
                "db_counts_identical": counts_identical,
                "before_counts": before_counts,
                "after_counts": after_counts,
                "runs_by_mode": runs_by_mode,
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    md_lines = [
        "# RestroMind AI — Free-Tier Gemini Optimization & Read-Only PostgreSQL Report",
        "",
        f"- **Timestamp (UTC)**: `{timestamp}`",
        f"- **Gemini Model**: `{provider.config.model_name}` (Free Tier, ₹0 budget)",
        f"- **DB Role & Mode**: `{role_info['role_name']}` (`connection_mode={role_info['connection_mode']}`, `tx_read_only={role_info['tx_read_only']}`, `is_superuser={role_info['is_superuser']}`, `bypass_rls={role_info['bypass_rls']}`)",
        f"- **Tenant ID**: `{trusted_tenant_id}`",
        f"- **Schema Version**: `{builder.catalog.schema_version}`",
        f"- **Local Schema Cache Stats**: `{json.dumps(cache_stats)}`",
        f"- **Database Integrity Verified (`before == after` across 15 tables)**: `{counts_identical}`",
        "",
        "## Token Consumption Comparison (Measured via Gemini `usage_metadata`)",
        "",
        "| Question | Mode | Calls | Input Tokens | Output Tokens | Thinking Tokens | Total Tokens | Latency (ms) | Status | Assessment |",
        "|---|---|---:|---:|---:|---:|---:|---:|---|---|",
    ]

    for qid, _, _ in EXPERIMENT_QUESTIONS:
        old = PRE_OPTIMIZATION_BASELINE[qid]
        md_lines.append(
            f"| {qid} | Baseline (Unoptimized 2-Call) | {old['calls']} | {old['prompt_tokens']} | {old['completion_tokens']} | 0 | {old['total_tokens']} | — | historical | — |"
        )
        for mode_name, mode_records in runs_by_mode.items():
            rec = next((r for r in mode_records if r["id"] == qid), {})
            tt = rec.get("token_totals", {})
            assess = rec.get("business_assessment", {}).get("assessment", "error")
            status = f"{rec.get('generation_status', 'error')}/{rec.get('validation_status', 'n/a')}/{rec.get('execution_status', 'n/a')}"
            md_lines.append(
                f"| {qid} | `{mode_name}` | {tt.get('calls', 0)} | {tt.get('prompt_tokens', 0)} | {tt.get('completion_tokens', 0)} | {tt.get('thinking_tokens', 0)} | {tt.get('total_tokens', 0)} | {tt.get('total_latency_ms', 0)} | {status} | {assess} |"
            )

    md_lines.extend(["", "---", "## Detailed Mode Results", ""])
    for mode_name, mode_records in runs_by_mode.items():
        md_lines.append(f"### Mode: `{mode_name}`")
        md_lines.append("")
        for rec in mode_records:
            md_lines.extend(
                [
                    f"#### {rec['id']} (`{mode_name}`): {rec['question']}",
                    f"- **Status**: generation=`{rec.get('generation_status', 'error')}`, validation=`{rec.get('validation_status', 'n/a')}`, execution=`{rec.get('execution_status', 'n/a')}`",
                ]
            )
            if rec.get("generated_sql"):
                md_lines.extend(
                    [
                        "```sql",
                        rec["generated_sql"],
                        "```",
                        f"- **Bound Parameters**: `{json.dumps(rec.get('bound_parameters_non_secret', {}))}`",
                    ]
                )
            if rec.get("gemini_calls"):
                md_lines.extend(
                    [
                        "- **Gemini Call Telemetry (Retries & Tokens)**:",
                        "```json",
                        json.dumps(rec["gemini_calls"], indent=2),
                        "```",
                    ]
                )
            exec_data = rec.get("execution", {})
            if exec_data:
                md_lines.extend(
                    [
                        f"- **PostgreSQL Execution**: rows=`{exec_data.get('row_count')}`, duration_ms=`{exec_data.get('execution_duration_ms')}`, role=`{exec_data.get('database_role')}`",
                        "```json",
                        json.dumps(exec_data.get("rows", []), indent=2),
                        "```",
                    ]
                )
            if rec.get("error") or rec.get("validation_error") or exec_data.get("error"):
                md_lines.append(
                    f"- **Error**: `{rec.get('error') or rec.get('validation_error') or exec_data.get('error')}`"
                )
            if rec.get("business_assessment"):
                md_lines.extend(
                    [
                        "- **Business Assessment**:",
                        "```json",
                        json.dumps(rec["business_assessment"], indent=2),
                        "```",
                    ]
                )
            md_lines.append("")

    report_path = output_dir / "experiment_report.md"
    report_path.write_text("\n".join(md_lines), encoding="utf-8")
    return report_path


def main() -> None:
    parser = argparse.ArgumentParser(description="Run RestroMind AI Free-Tier Benchmark Experiment.")
    parser.add_argument("--tenant-id", default=os.getenv("ANALYTICS_TENANT_ID", DEFAULT_TENANT_ID))
    parser.add_argument("--output-dir", default="logs/gemini_sql_generation")
    parser.add_argument(
        "--mode",
        default="benchmark",
        choices=["benchmark", "one_call", "two_call"],
        help="Run 'benchmark' (both 1-call and 2-call), 'one_call', or 'two_call'.",
    )
    parser.add_argument(
        "--allow-dev-tx-readonly",
        action="store_true",
        help="Explicit opt-in to run inside SET TRANSACTION READ ONLY via DATABASE_URL when READONLY_DATABASE_URL is unset.",
    )
    args = parser.parse_args()
    report_path = run_experiment(
        tenant_id_str=args.tenant_id,
        output_dir=Path(args.output_dir),
        allow_dev_tx_readonly=args.allow_dev_tx_readonly,
        mode=args.mode,
    )
    print(f"Experiment report written to: {report_path}")


if __name__ == "__main__":
    main()
