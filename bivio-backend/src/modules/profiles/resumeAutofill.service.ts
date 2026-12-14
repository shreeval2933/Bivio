import { Prisma } from '@prisma/client';
import { prisma } from '../../shared/prisma';
import { BadRequestError, ConflictError, ForbiddenError, NotFoundError } from '../../shared/errors';
import { enqueueAiJob } from '../matching/matching.queue';
import type { ApplyResumeInput } from './profiles.schema';

/**
 * Résumé -> profile autofill.
 *
 * bivio-ai parses an uploaded résumé (rule-based, no LLM) into a DRAFT stored on
 * the résumé row. Nothing reaches the profile until the candidate reviews it and
 * confirms items here, and confirmed items are MERGED: existing entries are kept,
 * duplicates are skipped. The same dedupe keys mark draft items as "already in
 * your profile" when the draft is read, so the two views never disagree.
 */

const norm = (s: string | null | undefined) => (s ?? '').toLowerCase().replace(/[^a-z0-9]/g, '');

const workKey = (e: { company?: string | null; startDate?: string | Date | null }) =>
  `${norm(e.company)}|${e.startDate ? new Date(e.startDate).getUTCFullYear() : ''}`;
const eduKey = (e: { institution?: string | null; endYear?: number | null }) =>
  `${norm(e.institution).slice(0, 24)}|${e.endYear ?? ''}`;
const certKey = (e: { name?: string | null }) => norm(e.name);
const langKey = (e: { language?: string | null }) => norm(e.language);

async function ownResume(userId: string, resumeId: string) {
  const candidate = await prisma.candidateProfile.findUnique({
    where: { userId },
    include: { skills: true, workExperience: true, education: true, certifications: true, languages: true },
  });
  if (!candidate) throw new NotFoundError('Candidate profile');
  const resume = await prisma.resume.findUnique({
    where: { id: resumeId },
    select: {
      id: true, candidateId: true, fileName: true, parseStatus: true, parseError: true,
      parsedAt: true, parserVersion: true, parsedData: true,
    },
  });
  if (!resume) throw new NotFoundError('Resume');
  if (resume.candidateId !== candidate.id) throw new ForbiddenError();
  return { candidate, resume };
}

type Draft = {
  skills?: Array<{ skillId: string }>;
  work?: Array<{ company?: string | null; startDate?: string | null }>;
  education?: Array<{ institution?: string | null; endYear?: number | null }>;
  certifications?: Array<{ name?: string | null }>;
  languages?: Array<{ language?: string | null }>;
  [k: string]: unknown;
};

export const resumeAutofillService = {
  /** The parse status and the draft, each item flagged `alreadyInProfile`. */
  async getParsed(userId: string, resumeId: string) {
    const { candidate, resume } = await ownResume(userId, resumeId);
    const base = {
      resumeId: resume.id, fileName: resume.fileName, status: resume.parseStatus ?? 'NOT_PARSED',
      error: resume.parseError, parsedAt: resume.parsedAt, parserVersion: resume.parserVersion,
    };
    if (resume.parseStatus !== 'DONE' || !resume.parsedData) return { ...base, draft: null };

    const draft = resume.parsedData as Draft;
    const has = {
      skills: new Set(candidate.skills.map((s) => s.skillId)),
      work: new Set(candidate.workExperience.map(workKey)),
      education: new Set(candidate.education.map(eduKey)),
      certifications: new Set(candidate.certifications.map(certKey)),
      languages: new Set(candidate.languages.map(langKey)),
    };
    return {
      ...base,
      draft: {
        ...draft,
        skills: (draft.skills ?? []).map((s) => ({ ...s, alreadyInProfile: has.skills.has(s.skillId) })),
        work: (draft.work ?? []).map((w) => ({ ...w, alreadyInProfile: has.work.has(workKey(w)) })),
        education: (draft.education ?? []).map((e) => ({ ...e, alreadyInProfile: has.education.has(eduKey(e)) })),
        certifications: (draft.certifications ?? []).map((c) => ({ ...c, alreadyInProfile: has.certifications.has(certKey(c)) })),
        languages: (draft.languages ?? []).map((l) => ({ ...l, alreadyInProfile: has.languages.has(langKey(l)) })),
      },
      current: {
        headline: candidate.headline, summary: candidate.summary,
        experienceYears: candidate.experienceYears !== null ? Number(candidate.experienceYears) : null,
        highestEducation: candidate.highestEducation,
      },
    };
  },

  /** Merge the items the candidate confirmed into their profile. */
  async apply(userId: string, resumeId: string, input: ApplyResumeInput) {
    const { candidate, resume } = await ownResume(userId, resumeId);
    if (resume.parseStatus !== 'DONE') {
      throw new ConflictError('This résumé has not been parsed yet');
    }

    if (input.skillIds.length) {
      const known = await prisma.skill.count({ where: { id: { in: input.skillIds }, isApproved: true } });
      if (known !== new Set(input.skillIds).size) throw new BadRequestError('Unknown skill in the selection');
    }

    const haveSkills = new Set(candidate.skills.map((s) => s.skillId));
    const haveWork = new Set(candidate.workExperience.map(workKey));
    const haveEdu = new Set(candidate.education.map(eduKey));
    const haveCert = new Set(candidate.certifications.map(certKey));
    const haveLang = new Set(candidate.languages.map(langKey));

    // Dedupe against the profile and within the request itself.
    const pick = <T>(items: T[], key: (t: T) => string, have: Set<string>) =>
      items.filter((it) => { const k = key(it); if (have.has(k)) return false; have.add(k); return true; });

    const skills = [...new Set(input.skillIds)].filter((id) => !haveSkills.has(id));
    const work = pick(input.work, workKey, haveWork);
    const education = pick(input.education, eduKey, haveEdu);
    const certifications = pick(input.certifications, certKey, haveCert);
    const languages = pick(input.languages, langKey, haveLang);
    const profile = Object.fromEntries(Object.entries(input.profile).filter(([, v]) => v !== undefined));

    await prisma.$transaction(async (tx) => {
      if (skills.length) {
        await tx.candidateSkill.createMany({
          data: skills.map((skillId) => ({ candidateId: candidate.id, skillId })), skipDuplicates: true,
        });
      }
      if (work.length) {
        await tx.workExperience.createMany({
          data: work.map((w) => ({
            candidateId: candidate.id, company: w.company, title: w.title, employmentType: w.employmentType,
            startDate: new Date(w.startDate), endDate: w.endDate ? new Date(w.endDate) : null,
            isCurrent: w.isCurrent, description: w.description ?? null,
          })),
        });
      }
      if (education.length) {
        await tx.candidateEducation.createMany({
          data: education.map((e) => ({ candidateId: candidate.id, ...e, grade: e.grade ?? null })),
        });
      }
      if (certifications.length) {
        await tx.certification.createMany({
          data: certifications.map((c) => ({
            candidateId: candidate.id, name: c.name, issuingOrg: c.issuingOrg, issueDate: new Date(c.issueDate),
            expiryDate: c.expiryDate ? new Date(c.expiryDate) : null, credentialUrl: c.credentialUrl ?? null,
          })),
        });
      }
      if (languages.length) {
        await tx.languageEntry.createMany({
          data: languages.map((l) => ({ candidateId: candidate.id, language: l.language, fluency: l.fluency })),
        });
      }
      if (Object.keys(profile).length) {
        await tx.candidateProfile.update({
          where: { id: candidate.id },
          data: {
            ...profile,
            ...(profile.experienceYears !== undefined
              ? { experienceYears: new Prisma.Decimal(profile.experienceYears as number) } : {}),
          },
        });
      }
    });

    return {
      added: {
        skills: skills.length, work: work.length, education: education.length,
        certifications: certifications.length, languages: languages.length,
        profileFields: Object.keys(profile),
      },
      skipped: {
        skills: input.skillIds.length - skills.length, work: input.work.length - work.length,
        education: input.education.length - education.length,
        certifications: input.certifications.length - certifications.length,
        languages: input.languages.length - languages.length,
      },
    };
  },

  /** Parse again (e.g. after a parser upgrade or a FAILED attempt). */
  async reparse(userId: string, resumeId: string) {
    const { resume } = await ownResume(userId, resumeId);
    if (resume.parseStatus === 'PENDING' || resume.parseStatus === 'PARSING') return { queued: false, status: resume.parseStatus };
    await prisma.resume.update({ where: { id: resume.id }, data: { parseStatus: 'PENDING', parseError: null } });
    await enqueueAiJob('PARSE_RESUME', resume.id, 0);
    return { queued: true, status: 'PENDING' };
  },
};
