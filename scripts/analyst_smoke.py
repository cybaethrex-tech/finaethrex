"""Smoke test of the analyst against the live Anthropic API. Costs real money.

Builds one small hand-written evidence pack for a made-up company, runs the real
analyst on it in mode "new" (two live calls) with an in-memory store, and prints the
outcome, both raw responses, their stop reasons and token counts, and the estimated
cost. Nothing is written to disk.

It refuses to run unless ANTHROPIC_API_KEY is set and --live is passed. It is not a
test: pytest collects only tests/, and CI never runs it. Run it by hand:

    source .venv/bin/activate
    python scripts/analyst_smoke.py --live
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = REPO / "config" / "analyst.toml"
REFUSED = 2


def build_pack():
    """A made-up company. Every name, figure and story here is invented."""
    from finaethrex.analyst import (
        EvidenceItem,
        EvidenceKind,
        EvidencePack,
        FundamentalsSnapshot,
        PriceSummary,
    )

    return EvidencePack(
        symbol="ZZQX",
        market="LSE",
        currency="GBP",
        as_of=date(2026, 11, 27),
        scores={"momentum": 0.81, "trend": 0.74, "quality": 0.66, "volatility": 0.52},
        raw_values={"last_close": Decimal("3.42"), "momentum_return": 0.27},
        price=PriceSummary(
            last_date=date(2026, 11, 27),
            last_close=Decimal("3.42"),
            high_52w=Decimal("3.60"),
            low_52w=Decimal("2.31"),
            change_1m=0.04,
            change_12m=0.29,
        ),
        fundamentals=(
            FundamentalsSnapshot(
                published_on=date(2026, 9, 10),
                period_end=date(2026, 6, 30),
                values={
                    "roe": Decimal("0.14"),
                    "debt_to_equity": Decimal("0.55"),
                    "revenue_growth": Decimal("0.08"),
                },
            ),
        ),
        evidence=(
            EvidenceItem(
                id="n1",
                kind=EvidenceKind.NEWS,
                source="Fictional Business Wire",
                published_at=datetime(2026, 11, 18, 8, 0, tzinfo=UTC),
                text=(
                    "Zenquix Kitchens plc (a fictional company) signed a three-year deal to "
                    "supply commercial ovens to a national pub chain, worth about 12 million "
                    "pounds a year."
                ),
            ),
            EvidenceItem(
                id="e1",
                kind=EvidenceKind.EARNINGS,
                source="Zenquix Kitchens plc",
                published_at=datetime(2026, 9, 10, 6, 0, tzinfo=UTC),
                text=(
                    "Half-year results: revenue up 8% to 61 million pounds; operating margin "
                    "9.2%, down from 9.8% on higher steel costs. Net debt 0.6 times EBITDA."
                ),
            ),
        ),
    )


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run the analyst once against the live Anthropic API (costs money)."
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="required: confirms you mean to call the live API and pay for it",
    )
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG, help="analyst config (TOML)")
    return parser.parse_args(argv)


def now() -> datetime:
    return datetime.now(UTC)


def refuse(message: str) -> int:
    print(f"analyst_smoke: refusing to run: {message}", file=sys.stderr)
    return REFUSED


def show_call(row) -> None:
    print(f"\n--- call {row.call_index}, attempt {row.attempt} ---")
    print(f"model:          {row.model}")
    print(f"request id:     {row.request_id}")
    print(f"stop reason:    {row.stop_reason}")
    print(f"failure reason: {row.failure_reason}")
    print(
        "tokens:         "
        f"input {row.input_tokens}, output {row.output_tokens}, "
        f"cache write {row.cache_creation_input_tokens}, "
        f"cache read {row.cache_read_input_tokens}"
    )
    print("raw response:")
    try:
        print(json.dumps(json.loads(row.response), indent=2, ensure_ascii=False))
    except json.JSONDecodeError:
        print(row.response)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    # Both guards come first, before anything that could reach the network.
    if not args.live:
        return refuse("pass --live to call the live API (each run costs money)")
    if not os.environ.get("ANTHROPIC_API_KEY", "").strip():
        return refuse("ANTHROPIC_API_KEY is not set in the environment")

    from finaethrex.analyst import Mode, Subject, load_config, run_analyst
    from finaethrex.analyst.anthropic_client import AnthropicClient
    from finaethrex.store import Store, connect, migrate

    config = load_config(args.config)
    conn = connect(":memory:")
    try:
        migrate(conn, now())
        store = Store(conn)
        run = store.start_run(now())
        pack = build_pack()
        # The made-up company is a London share in pounds.
        candidate = store.add_candidate(run.id, pack.symbol, pack.currency, {}, now(), market="LSE")
        subject = Subject(candidate.id, Mode.NEW, pack)

        print(
            f"model {config.model.name}, effort {config.model.effort}, "
            f"max_tokens {config.model.max_tokens}: two live calls for {pack.symbol}"
        )
        summary = run_analyst(
            store, run.id, [subject], AnthropicClient(config.model), config, clock=now
        )

        rows = store.get_analyses(run.id)
        for row in (r for r in rows if r.kind == "call"):
            show_call(row)

        (result,) = summary.results
        print("\n=== outcome ===")
        print(f"outcome:    {result.outcome.value}")
        print(f"reason:     {None if result.reason is None else result.reason.value}")
        if result.verdict is not None:
            v = result.verdict
            print(f"verdict:    {v.verdict} (confidence {v.confidence})")
            print(f"thesis:     {v.thesis}")
            print(f"invalidate: {v.invalidation}")
            print(f"risks:      {'; '.join(v.key_risks)}")
            print(f"evidence:   {', '.join(v.evidence_ids)}")
        outcome_row = next(r for r in rows if r.kind == "outcome")
        print(f"prompt hash: {outcome_row.prompt_hash}")

        u = summary.usage
        print("\n=== run ===")
        print(f"calls:      {summary.calls}")
        print(
            f"tokens:     {u.total} total (input {u.input_tokens}, output {u.output_tokens}, "
            f"cache write {u.cache_creation_input_tokens}, "
            f"cache read {u.cache_read_input_tokens})"
        )
        print(f"est. cost:  {summary.estimated_cost} {summary.cost_currency}")
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
