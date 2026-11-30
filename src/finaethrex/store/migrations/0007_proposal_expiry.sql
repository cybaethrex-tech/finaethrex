-- 0007: proposal expiry.
--
-- A proposal from an analysis can be approved only while its run is the most recent
-- run that succeeded. Once a newer run succeeds (a later as_of, or a --rerun of the
-- same one), the older run's proposals were priced and gated against an account and
-- prices that are out of date: they have expired. They stay visible and can still be
-- rejected. "Most recent" is by run id: runs are started one at a time (the pipeline
-- refuses to start while one is open), so ids follow start order whatever the clock.
--
-- Rule and manual exits do not depend on any run and are exempt, as in 0006: a
-- position can always be exited by hand.

CREATE TRIGGER approvals_analysis_run_is_latest BEFORE INSERT ON approvals
WHEN NEW.decision = 'approve'
    AND EXISTS (
        SELECT 1 FROM proposals p
        WHERE p.id = NEW.proposal_id AND p.source = 'analysis'
            -- a run that has not succeeded is refused by 0006, with its own message
            AND (SELECT status FROM runs WHERE id = p.run_id) IS 'succeeded'
            AND p.run_id IS NOT (SELECT max(id) FROM runs WHERE status = 'succeeded'))
BEGIN SELECT RAISE(ABORT, 'approvals: a proposal from an analysis can be approved only from the most recent run that succeeded'); END;
