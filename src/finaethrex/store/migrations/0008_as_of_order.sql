-- 0008: a pipeline run's as_of may not be earlier than that of a run that succeeded.
--
-- The pipeline already refuses a backdated run (check_can_start, even with --rerun).
-- This is the database's backstop for proposal expiry (0007), which takes the most
-- recent successful run by id: with this rule a higher id never has an older as_of,
-- so "most recent by id" is also "latest as_of". The same as_of is allowed (--rerun),
-- and a failed run sets no floor.

CREATE TRIGGER pipeline_runs_as_of_not_backdated BEFORE INSERT ON pipeline_runs
WHEN EXISTS (
    SELECT 1 FROM pipeline_runs other JOIN runs r ON r.id = other.run_id
    WHERE r.status = 'succeeded' AND other.as_of > NEW.as_of)
BEGIN SELECT RAISE(ABORT, 'pipeline_runs: as_of is earlier than the as_of of a run that succeeded'); END;
