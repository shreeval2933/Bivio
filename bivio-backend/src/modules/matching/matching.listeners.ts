import { prisma } from '../../shared/prisma';
import { events, type DomainEvents } from '../../shared/events';
import { enqueueAiJob } from './matching.queue';

/**
 * Turns domain events into rescoring work for the AI matching engine.
 * Fire-and-forget like the notification listeners: a failure to enqueue is
 * logged and never affects the request that triggered it (scores just stay
 * at their previous version until the next trigger).
 */
let registered = false;

function on<K extends keyof DomainEvents>(event: K, handler: (p: DomainEvents[K]) => Promise<void>) {
  events.on(event, (payload) => {
    handler(payload).catch((err) => console.error(`[matching] ${String(event)} enqueue failed:`, err));
  });
}

export function registerMatchingListeners() {
  if (registered) return;
  registered = true;

  // A newly published job: score the whole talent pool against it.
  on('JobPublished', ({ jobId }) => enqueueAiJob('SCORE_JOB', jobId, 0));

  // Job text/skills edited, or job reopened. The worker ignores non-OPEN jobs.
  on('JobMatchingInputsChanged', ({ jobId }) => enqueueAiJob('SCORE_JOB', jobId));

  // Candidate edited their profile: rescore them against every open job.
  on('CandidateProfileChanged', async ({ userId }) => {
    const candidate = await prisma.candidateProfile.findUnique({ where: { userId }, select: { id: true } });
    if (candidate) await enqueueAiJob('SCORE_CANDIDATE', candidate.id);
  });

  // New résumé: extract its text and an autofill draft (rule-based, no LLM).
  // The parser then queues SCORE_CANDIDATE itself, since the text feeds matching.
  on('ResumeUploaded', ({ resumeId }) => enqueueAiJob('PARSE_RESUME', resumeId, 0));
}
