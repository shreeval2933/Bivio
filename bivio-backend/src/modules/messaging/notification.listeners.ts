import type { NotificationPriority, NotificationType } from '@prisma/client';
import { prisma } from '../../shared/prisma';
import { events, type DomainEvents } from '../../shared/events';

/**
 * Turns domain events into in-app notifications (the bell + /notifications
 * page). Services only emit events; this module decides who hears about what.
 *
 * Every handler is fire-and-forget: it runs after the request's own work is
 * done, and a failure here is logged but never surfaces to the user or rolls
 * anything back. Links point at the page each role actually uses.
 */

interface NotifyInput {
  type: NotificationType;
  title: string;
  body?: string;
  actionUrl?: string;
  priority?: NotificationPriority;
}

async function notify(userIds: Array<string | null | undefined>, n: NotifyInput) {
  const ids = [...new Set(userIds.filter((id): id is string => !!id))];
  if (ids.length === 0) return;
  await prisma.notification.createMany({
    data: ids.map((userId) => ({
      userId, type: n.type, title: n.title, body: n.body, actionUrl: n.actionUrl, priority: n.priority ?? 'MEDIUM',
    })),
  });
  events.emit('NotificationsCreated', { userIds: ids });
}

function on<K extends keyof DomainEvents>(event: K, handler: (payload: DomainEvents[K]) => Promise<void>) {
  events.on(event, (payload) => {
    handler(payload).catch((err) => console.error(`[notifications] ${String(event)} handler failed:`, err));
  });
}

const inr = (n: unknown) => `₹${Number(n).toLocaleString('en-IN')}`;
const companyOf = (job: { company?: { name: string } | null }) => job.company?.name ?? 'the hiring team';

// Shared includes
const applicationInclude = {
  candidate: { select: { userId: true, user: { select: { fullName: true } } } },
  job: { select: { id: true, title: true, recruiter: { select: { userId: true } }, company: { select: { name: true } } } },
  currentStage: { select: { name: true, stageType: true } },
} as const;

const milestoneInclude = {
  contract: {
    select: {
      id: true,
      job: { select: { title: true } },
      client: { select: { userId: true } },
      freelancer: { select: { userId: true, user: { select: { fullName: true } } } },
    },
  },
} as const;

let registered = false;

export function registerNotificationListeners() {
  if (registered) return; // idempotent — safe if imported twice
  registered = true;

  // ── Full-time hiring ────────────────────────────────────────────────────
  on('ApplicationSubmitted', async ({ applicationId }) => {
    const a = await prisma.application.findUnique({ where: { id: applicationId }, include: applicationInclude });
    if (!a) return;
    await notify([a.job.recruiter.userId], {
      type: 'APPLICATION_UPDATE',
      title: `New applicant for ${a.job.title}`,
      body: `${a.candidate.user.fullName} applied${a.source === 'INVITED' ? ' after accepting your invitation' : ''}.`,
      actionUrl: `/recruiter/applications/${a.id}`,
    });
  });

  on('ApplicationStageChanged', async ({ applicationId }) => {
    const a = await prisma.application.findUnique({ where: { id: applicationId }, include: applicationInclude });
    if (!a) return;
    const stage = a.currentStage?.name ?? 'the next stage';
    await notify([a.candidate.userId], {
      type: 'APPLICATION_UPDATE',
      title: `You moved to ${stage}`,
      body: `Your application for ${a.job.title} at ${companyOf(a.job)} has progressed.`,
      actionUrl: '/applications',
    });
  });

  on('ApplicationRejected', async ({ applicationId }) => {
    const a = await prisma.application.findUnique({ where: { id: applicationId }, include: applicationInclude });
    if (!a) return;
    await notify([a.candidate.userId], {
      type: 'APPLICATION_UPDATE',
      priority: 'LOW',
      title: `Update on ${a.job.title}`,
      body: `${companyOf(a.job)} has decided not to move forward with your application. Keep going — new roles are posted every day.`,
      actionUrl: '/applications',
    });
  });

  on('InterviewChanged', async ({ interviewId, action }) => {
    const iv = await prisma.interview.findUnique({
      where: { id: interviewId }, include: { application: { include: applicationInclude } },
    });
    if (!iv) return;
    const when = iv.scheduledAt.toLocaleString('en-IN', { dateStyle: 'medium', timeStyle: 'short', timeZone: 'Asia/Kolkata' });
    const titles = {
      SCHEDULED: `Interview scheduled: ${iv.application.job.title}`,
      RESCHEDULED: `Interview rescheduled: ${iv.application.job.title}`,
      CANCELLED: `Interview cancelled: ${iv.application.job.title}`,
    } as const;
    await notify([iv.application.candidate.userId], {
      type: 'APPLICATION_UPDATE',
      priority: action === 'CANCELLED' ? 'MEDIUM' : 'HIGH',
      title: titles[action],
      body: action === 'CANCELLED'
        ? `Round ${iv.roundNo} with ${companyOf(iv.application.job)} has been cancelled.`
        : `Round ${iv.roundNo} with ${companyOf(iv.application.job)} on ${when} IST.`,
      actionUrl: '/applications',
    });
  });

  on('OfferExtended', async ({ offerId }) => {
    const o = await prisma.offer.findUnique({ where: { id: offerId }, include: { application: { include: applicationInclude } } });
    if (!o) return;
    await notify([o.application.candidate.userId], {
      type: 'APPLICATION_UPDATE',
      priority: 'CRITICAL',
      title: `🎉 Offer from ${companyOf(o.application.job)}`,
      body: `${o.application.job.title} — ${inr(o.compensation)} per year. Please respond before it expires.`,
      actionUrl: '/offers',
    });
  });

  on('OfferResponded', async ({ offerId, accepted }) => {
    const o = await prisma.offer.findUnique({ where: { id: offerId }, include: { application: { include: applicationInclude } } });
    if (!o) return;
    await notify([o.application.job.recruiter.userId], {
      type: 'APPLICATION_UPDATE',
      priority: 'HIGH',
      title: accepted
        ? `${o.application.candidate.user.fullName} accepted your offer`
        : `${o.application.candidate.user.fullName} declined your offer`,
      body: `${o.application.job.title}${accepted ? ' — marked as hired.' : '.'}`,
      actionUrl: '/recruiter/offers',
    });
  });

  on('InvitationSent', async ({ invitationId }) => {
    const inv = await prisma.invitation.findUnique({
      where: { id: invitationId },
      include: { candidate: { select: { userId: true } }, job: { select: { id: true, title: true, jobType: true, company: { select: { name: true } } } } },
    });
    if (!inv) return;
    await notify([inv.candidate.userId], {
      type: 'INVITE',
      priority: 'HIGH',
      title: `${companyOf(inv.job)} invited you to apply`,
      body: `${inv.job.title}${inv.message ? ` — “${inv.message.slice(0, 120)}”` : ''}`,
      actionUrl: inv.job.jobType === 'FREELANCE' ? `/freelance-jobs/${inv.job.id}` : `/jobs/${inv.job.id}`,
    });
  });

  on('InvitationResponded', async ({ invitationId, accepted }) => {
    const inv = await prisma.invitation.findUnique({
      where: { id: invitationId },
      include: {
        recruiter: { select: { userId: true } },
        candidate: { select: { user: { select: { fullName: true } } } },
        job: { select: { id: true, title: true } },
      },
    });
    if (!inv) return;
    await notify([inv.recruiter.userId], {
      type: 'INVITE',
      priority: 'LOW',
      title: `${inv.candidate.user.fullName} ${accepted ? 'accepted' : 'declined'} your invitation`,
      body: inv.job.title,
      actionUrl: `/recruiter/jobs/${inv.job.id}`,
    });
  });

  // ── Freelance ───────────────────────────────────────────────────────────
  on('ProposalSubmitted', async ({ proposalId }) => {
    const p = await prisma.proposal.findUnique({
      where: { id: proposalId },
      include: { candidate: { select: { user: { select: { fullName: true } } } }, job: { select: { title: true, recruiter: { select: { userId: true } } } } },
    });
    if (!p) return;
    await notify([p.job.recruiter.userId], {
      type: 'PROPOSAL_UPDATE',
      title: `New proposal on ${p.job.title}`,
      body: `${p.candidate.user.fullName} bid ${inr(p.bidAmount)}.`,
      actionUrl: '/recruiter/proposals',
    });
  });

  on('ProposalStatusChanged', async ({ proposalId, status }) => {
    const p = await prisma.proposal.findUnique({
      where: { id: proposalId },
      include: { candidate: { select: { userId: true } }, job: { select: { title: true, company: { select: { name: true } } } } },
    });
    if (!p) return;
    await notify([p.candidate.userId], {
      type: 'PROPOSAL_UPDATE',
      priority: status === 'SHORTLISTED' ? 'HIGH' : 'LOW',
      title: status === 'SHORTLISTED' ? `You were shortlisted for ${p.job.title}` : `Update on your proposal for ${p.job.title}`,
      body: status === 'SHORTLISTED'
        ? `${companyOf(p.job)} shortlisted your proposal.`
        : `${companyOf(p.job)} went with another proposal this time.`,
      actionUrl: '/proposals',
    });
  });

  on('ProposalAccepted', async ({ contractId }) => {
    const c = await prisma.contract.findUnique({
      where: { id: contractId },
      include: { job: { select: { title: true, company: { select: { name: true } } } }, freelancer: { select: { userId: true } } },
    });
    if (!c) return;
    await notify([c.freelancer.userId], {
      type: 'PROPOSAL_UPDATE',
      priority: 'CRITICAL',
      title: `🎉 Proposal accepted: ${c.job.title}`,
      body: `${companyOf(c.job)} hired you. Work starts once the first milestone is funded.`,
      actionUrl: `/contracts/${c.id}`,
    });
  });

  on('MilestoneFunded', async ({ milestoneId }) => {
    const m = await prisma.milestone.findUnique({ where: { id: milestoneId }, include: milestoneInclude });
    if (!m) return;
    await notify([m.contract.freelancer.userId], {
      type: 'MILESTONE_UPDATE',
      priority: 'HIGH',
      title: `Milestone funded: ${m.title}`,
      body: `${inr(m.amount)} is in escrow for ${m.contract.job.title}. You can start work.`,
      actionUrl: `/contracts/${m.contract.id}`,
    });
  });

  on('MilestoneSubmitted', async ({ milestoneId }) => {
    const m = await prisma.milestone.findUnique({ where: { id: milestoneId }, include: milestoneInclude });
    if (!m) return;
    await notify([m.contract.client.userId], {
      type: 'MILESTONE_UPDATE',
      priority: 'HIGH',
      title: `Work submitted: ${m.title}`,
      body: `${m.contract.freelancer.user.fullName} submitted work on ${m.contract.job.title}. Review and approve or request changes.`,
      actionUrl: `/recruiter/contracts/${m.contract.id}`,
    });
  });

  on('MilestoneRevisionRequested', async ({ milestoneId }) => {
    const m = await prisma.milestone.findUnique({ where: { id: milestoneId }, include: milestoneInclude });
    if (!m) return;
    await notify([m.contract.freelancer.userId], {
      type: 'MILESTONE_UPDATE',
      priority: 'HIGH',
      title: `Revision requested: ${m.title}`,
      body: `The client asked for changes on ${m.contract.job.title}. See their feedback on the milestone.`,
      actionUrl: `/contracts/${m.contract.id}`,
    });
  });

  on('MilestoneReleased', async ({ milestoneId }) => {
    const m = await prisma.milestone.findUnique({ where: { id: milestoneId }, include: milestoneInclude });
    if (!m) return;
    await notify([m.contract.freelancer.userId], {
      type: 'PAYMENT',
      priority: 'HIGH',
      title: `Payment released: ${m.title}`,
      body: `${inr(m.amount)} approved on ${m.contract.job.title} (platform fee deducted). Check your wallet.`,
      actionUrl: '/wallet',
    });
  });

  on('DisputeRaised', async ({ disputeId }) => {
    const d = await prisma.dispute.findUnique({ where: { id: disputeId }, include: { milestone: { include: milestoneInclude } } });
    if (!d) return;
    const c = d.milestone.contract;
    const otherParty = d.raisedByUserId === c.client.userId ? c.freelancer.userId : c.client.userId;
    const otherIsClient = otherParty === c.client.userId;
    await notify([otherParty], {
      type: 'DISPUTE',
      priority: 'CRITICAL',
      title: `Dispute opened on ${d.milestone.title}`,
      body: `Escrow for this milestone is frozen while an admin reviews it (${c.job.title}).`,
      actionUrl: otherIsClient ? `/recruiter/contracts/${c.id}` : `/contracts/${c.id}`,
    });
    const admins = await prisma.user.findMany({ where: { role: 'ADMIN', deletedAt: null }, select: { id: true } });
    await notify(admins.map((a) => a.id), {
      type: 'DISPUTE',
      priority: 'HIGH',
      title: `New dispute: ${d.milestone.title}`,
      body: `${c.job.title} — awaiting assignment.`,
      actionUrl: `/admin/disputes/${d.id}`,
    });
  });

  on('DisputeResolved', async ({ disputeId }) => {
    const d = await prisma.dispute.findUnique({ where: { id: disputeId }, include: { milestone: { include: milestoneInclude } } });
    if (!d) return;
    const c = d.milestone.contract;
    const split = `${inr(d.amountToFreelancer ?? 0)} to the freelancer, ${inr(d.amountToClient ?? 0)} to the client`;
    await notify([c.freelancer.userId], {
      type: 'DISPUTE', priority: 'HIGH',
      title: `Dispute resolved: ${d.milestone.title}`, body: `Decision: ${split}.`, actionUrl: `/contracts/${c.id}`,
    });
    await notify([c.client.userId], {
      type: 'DISPUTE', priority: 'HIGH',
      title: `Dispute resolved: ${d.milestone.title}`, body: `Decision: ${split}.`, actionUrl: `/recruiter/contracts/${c.id}`,
    });
  });

  // ── Account ─────────────────────────────────────────────────────────────
  on('UserModerated', async ({ userId, action }) => {
    const messages: Record<string, string> = {
      WARN: 'You have received a warning from the Bivio trust & safety team. Please review our community guidelines.',
      SUSPEND: 'Your account has been temporarily suspended.',
      BAN: 'Your account has been banned.',
      UNBAN: 'Your account has been restored. Welcome back.',
    };
    await notify([userId], {
      type: 'SYSTEM',
      priority: action === 'UNBAN' ? 'MEDIUM' : 'CRITICAL',
      title: action === 'UNBAN' ? 'Account restored' : 'Account notice',
      body: messages[action] ?? `Moderation action: ${action}`,
    });
  });
}
