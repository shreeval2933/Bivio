import { Router } from 'express';
import { z } from 'zod';
import { authenticate, AuthenticatedRequest } from '../../middleware/authenticate';
import { authorize } from '../../middleware/authorize';
import { validate } from '../../middleware/validate';
import { prisma } from '../../shared/prisma';
import { ForbiddenError, NotFoundError } from '../../shared/errors';
import { enqueueAiJob } from './matching.queue';

const router = Router();

/**
 * Scores are computed asynchronously by the Python AI service (bivio-ai) and
 * stored in match_scores. These routes only READ them (or queue a recompute):
 * a page load never waits on embeddings or an LLM.
 */

// Public-safe user fields. Never return the whole User row: it carries the
// password hash and other private columns.
const SAFE_USER = { select: { id: true, fullName: true, profileImage: true } } as const;

async function assertRecruiterOwnsJob(userId: string, jobId: string) {
  const job = await prisma.job.findUnique({
    where: { id: jobId },
    select: { id: true, recruiter: { select: { userId: true } } },
  });
  if (!job) throw new NotFoundError('Job not found');
  if (job.recruiter.userId !== userId) throw new ForbiddenError();
}

// Ranked talent pool for one job — includes strong matches who have NOT applied,
// since those are exactly the people a recruiter wants to invite.
router.get('/jobs/:id/candidates', authenticate, authorize('RECRUITER'), async (req: AuthenticatedRequest, res, next) => {
  try {
    await assertRecruiterOwnsJob(req.user!.id, req.params.id);
    const limit = Math.min(Math.max(Number(req.query.limit) || 50, 1), 200);
    const scores = await prisma.matchScore.findMany({
      where: { jobId: req.params.id, isCurrent: true, candidate: { user: { accountStatus: 'ACTIVE' } } },
      include: {
        candidate: {
          include: {
            user: SAFE_USER,
            skills: { include: { skill: true } },
            portfolio: { include: { projects: { orderBy: { displayOrder: "asc" } } } },
            applications: { where: { jobId: req.params.id }, select: { id: true, status: true, currentStageId: true } },
          },
        },
      },
      orderBy: { score: 'desc' },
      take: limit,
    });
    res.json(scores);
  } catch (err) { next(err); }
});

// Candidate's own match for a job ("how well do I fit?"). null until scored.
router.get('/jobs/:id/my-match', authenticate, authorize('CANDIDATE'), async (req: AuthenticatedRequest, res, next) => {
  try {
    const candidate = await prisma.candidateProfile.findUnique({ where: { userId: req.user!.id }, select: { id: true } });
    if (!candidate) return res.json(null);
    const score = await prisma.matchScore.findFirst({
      where: { jobId: req.params.id, candidateId: candidate.id, isCurrent: true },
      select: { score: true, breakdown: true, explanation: true, modelVersion: true, computedAt: true },
    });
    res.json(score);
  } catch (err) { next(err); }
});

// On-demand recompute (e.g. a "Refresh ranking" button). Queues work for the
// Python worker and returns immediately.
const computeSchema = z.object({ jobId: z.string().uuid() });
router.post('/match-scores/compute', authenticate, authorize('RECRUITER'), validate(computeSchema), async (req: AuthenticatedRequest, res, next) => {
  try {
    const { jobId } = req.body as z.infer<typeof computeSchema>;
    await assertRecruiterOwnsJob(req.user!.id, jobId);
    await enqueueAiJob('SCORE_JOB', jobId, 0);
    res.status(202).json({ queued: true, jobId });
  } catch (err) { next(err); }
});

export const matchingRoutes = router;
