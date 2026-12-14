import { prisma } from '../../shared/prisma';

/**
 * Producer side of the AI work queue (`ai_jobs`). The consumer is the Python
 * worker in bivio-ai, which claims rows with SELECT ... FOR UPDATE SKIP LOCKED.
 *
 * Why a Postgres table and not BullMQ: it works across languages, needs no
 * extra infrastructure, and doesn't burn per-command Redis quota by polling.
 *
 * Debounce: the partial unique index `uq_ai_jobs_pending` allows one PENDING
 * row per (kind, entity). A second trigger while one is pending just pushes
 * its run_after later, so ten quick profile edits become one rescore that
 * runs a few seconds after the last edit.
 */
export type AiJobKind = 'SCORE_JOB' | 'SCORE_CANDIDATE' | 'PARSE_RESUME';

const DEBOUNCE_SECONDS = 5;

export async function enqueueAiJob(kind: AiJobKind, entityId: string, delaySeconds = DEBOUNCE_SECONDS) {
  await prisma.$executeRaw`
    INSERT INTO ai_jobs (id, kind, entity_id, status, run_after, created_at, updated_at)
    VALUES (
      gen_random_uuid(), ${kind}, ${entityId}::uuid, 'PENDING',
      (now() AT TIME ZONE 'UTC') + make_interval(secs => ${delaySeconds}),
      (now() AT TIME ZONE 'UTC'), (now() AT TIME ZONE 'UTC')
    )
    ON CONFLICT (kind, entity_id) WHERE status = 'PENDING'
    DO UPDATE SET run_after = GREATEST(ai_jobs.run_after, EXCLUDED.run_after),
                  updated_at = EXCLUDED.updated_at`;
}
