-- Work-conserving admission (Discussion #179): the default per-tenant limit only binds while
-- another tenant has queued jobs, so a lone tenant can use every free global slot instead of
-- waiting behind 3 running jobs. With several tenants queued, admission stays round-robin.
-- A tenant's own tenant_settings.max_running_jobs is still always enforced.
CREATE OR REPLACE FUNCTION admit_jobs(p_per_tenant integer, p_global integer)
    RETURNS TABLE (job_id uuid, job_tenant_id uuid)
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = public, pg_temp
AS $$
DECLARE
    v_slots integer;
    v_cap integer;
BEGIN
    PERFORM pg_advisory_xact_lock(hashtext('docqa.admit_jobs'));
    SELECT p_global - count(*) INTO v_slots FROM jobs WHERE status = 'running';
    IF v_slots <= 0 THEN
        RETURN;
    END IF;
    SELECT CASE WHEN count(DISTINCT j.tenant_id) > 1 THEN p_per_tenant ELSE p_global END
    INTO v_cap
    FROM jobs j
    JOIN tenants t ON t.id = j.tenant_id AND t.status <> 'suspended'
    WHERE j.status = 'queued';
    RETURN QUERY
    WITH running AS (
        SELECT j.tenant_id, count(*) AS n FROM jobs j WHERE j.status = 'running' GROUP BY j.tenant_id
    ), ranked AS (
        SELECT j.id, j.priority, j.created_at,
               row_number() OVER (PARTITION BY j.tenant_id ORDER BY j.priority, j.created_at) AS rn,
               COALESCE(s.max_running_jobs, v_cap) - COALESCE(r.n, 0) AS free
        FROM jobs j
        JOIN tenants t ON t.id = j.tenant_id AND t.status <> 'suspended'
        LEFT JOIN running r ON r.tenant_id = j.tenant_id
        LEFT JOIN tenant_settings s ON s.tenant_id = j.tenant_id
        WHERE j.status = 'queued'
    ), picked AS (
        SELECT k.id FROM ranked k WHERE k.rn <= k.free
        ORDER BY k.rn, k.priority, k.created_at
        LIMIT v_slots
    ), locked AS (
        SELECT j.id FROM jobs j WHERE j.id IN (SELECT p.id FROM picked p)
        FOR UPDATE SKIP LOCKED
    )
    UPDATE jobs j SET status = 'running', admitted_at = now()
    FROM locked l WHERE j.id = l.id
    RETURNING j.id, j.tenant_id;
END
$$;

-- CREATE OR REPLACE keeps the owner and grants; restated so this file stands on its own.
ALTER FUNCTION admit_jobs(integer, integer) OWNER TO docqa_admission;
REVOKE ALL ON FUNCTION admit_jobs(integer, integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION admit_jobs(integer, integer) TO docqa_worker;
