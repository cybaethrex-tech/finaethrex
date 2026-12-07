-- 0010: each market's data date in a pipeline run (src/finaethrex/markets.py).
--
-- market_dates_json: {"US": "2026-12-04"}, the date each market other than London was
-- read as of; London's is the run's as_of. A run recorded before this migration has
-- '{}': it read London only. A rerun reads the dates its earlier run kept, so it reads
-- exactly the same data.

ALTER TABLE pipeline_runs ADD COLUMN market_dates_json TEXT NOT NULL DEFAULT '{}'
    CHECK (typeof(market_dates_json) = 'text' AND json_valid(market_dates_json)
           AND json_type(market_dates_json) = 'object');
