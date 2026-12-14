'use client';

import React, { useEffect, useMemo, useState } from 'react';
import {
  Alert, Box, Button, Checkbox, Chip, CircularProgress, Dialog, DialogActions, DialogContent,
  DialogTitle, Divider, FormControlLabel, Grid, MenuItem, Stack, TextField, Typography,
} from '@mui/material';
import AutoFixHighIcon from '@mui/icons-material/AutoFixHigh';
import { useApplyResumeAutofillMutation, useGetResumeParsedQuery } from '@/store/api/profilesApi';
import type { ResumeApplyBody, ResumeApplyResult, ResumeDraft } from '@/types';

/**
 * Review the draft bivio-ai extracted from a résumé (rule-based parser, no LLM)
 * and choose what goes into the profile. Nothing is saved until "Apply";
 * the backend then MERGES the selection (existing entries are never removed).
 */

type Fluency = 'BASIC' | 'CONVERSATIONAL' | 'FLUENT' | 'NATIVE';
type EmploymentType = 'FULL_TIME' | 'CONTRACT' | 'INTERNSHIP' | 'FREELANCE';

interface WorkRow { on: boolean; locked: boolean; confidence: number; title: string; company: string; employmentType: EmploymentType; start: string; end: string; isCurrent: boolean; description: string }
interface EduRow { on: boolean; locked: boolean; confidence: number; estimated: string[]; institution: string; degree: string; fieldOfStudy: string; startYear: string; endYear: string; grade: string }
interface CertRow { on: boolean; locked: boolean; name: string; issuingOrg: string; issued: string }
interface LangRow { on: boolean; locked: boolean; language: string; fluency: Fluency | '' }

const month = (iso: string | null | undefined) => (iso ? iso.substring(0, 7) : '');
const toIso = (yyyyMm: string) => `${yyyyMm}-01T00:00:00.000Z`;
const isMonth = (v: string) => /^\d{4}-\d{2}$/.test(v);
const isYear = (v: string) => /^\d{4}$/.test(v);

function workErrors(w: WorkRow): string[] {
  const e: string[] = [];
  if (!w.title.trim()) e.push('title');
  if (!w.company.trim()) e.push('company');
  if (!isMonth(w.start)) e.push('start date');
  if (!w.isCurrent && w.end && !isMonth(w.end)) e.push('end date');
  if (!w.isCurrent && isMonth(w.end) && w.end < w.start) e.push('end before start');
  return e;
}
function eduErrors(r: EduRow): string[] {
  const e: string[] = [];
  if (!r.institution.trim()) e.push('institution');
  if (!r.degree.trim()) e.push('degree');
  if (!r.fieldOfStudy.trim()) e.push('field of study');
  if (!isYear(r.startYear) || !isYear(r.endYear)) e.push('years');
  else if (Number(r.startYear) > Number(r.endYear)) e.push('start after end');
  return e;
}
const certErrors = (c: CertRow) => [!c.name.trim() && 'name', !c.issuingOrg.trim() && 'issuer', !isMonth(c.issued) && 'issue date'].filter(Boolean) as string[];

function SectionTitle({ title, count, hint }: { title: string; count: number; hint?: string }) {
  return (
    <Box sx={{ mt: 3, mb: 1.5 }}>
      <Typography variant="subtitle1" sx={{ fontWeight: 800 }}>{title} <Typography component="span" color="text.secondary">({count})</Typography></Typography>
      {hint && <Typography variant="caption" color="text.secondary">{hint}</Typography>}
    </Box>
  );
}

function RowBox({ on, locked, children }: { on: boolean; locked: boolean; children: React.ReactNode }) {
  return (
    <Box sx={{ p: 1.5, mb: 1.5, borderRadius: 2, border: '1px solid', borderColor: on ? 'primary.light' : 'divider', bgcolor: locked ? 'action.hover' : on ? 'rgba(37,99,235,0.03)' : 'transparent', opacity: locked ? 0.7 : 1 }}>
      {children}
    </Box>
  );
}

export default function ResumeAutofillDialog({ resumeId, open, onClose, onApplied }: {
  resumeId: string | null; open: boolean; onClose: () => void; onApplied: (r: ResumeApplyResult) => void;
}) {
  const { data, isFetching, isError } = useGetResumeParsedQuery(resumeId ?? '', { skip: !open || !resumeId, refetchOnMountOrArgChange: true });
  const [apply, { isLoading: isApplying }] = useApplyResumeAutofillMutation();
  const draft: ResumeDraft | null = data?.draft ?? null;

  const [skillOn, setSkillOn] = useState<Record<string, boolean>>({});
  const [work, setWork] = useState<WorkRow[]>([]);
  const [edu, setEdu] = useState<EduRow[]>([]);
  const [certs, setCerts] = useState<CertRow[]>([]);
  const [langs, setLangs] = useState<LangRow[]>([]);
  const [profile, setProfile] = useState({ headline: false, summary: false, experienceYears: false, highestEducation: false });
  const [error, setError] = useState('');

  // Initialise selections whenever a new draft arrives. Defaults are cautious:
  // only complete, confident items not already in the profile start ticked.
  useEffect(() => {
    if (!draft) return;
    setSkillOn(Object.fromEntries(draft.skills.map((s) => [s.skillId, !s.alreadyInProfile && s.confidence >= 0.75])));
    setWork(draft.work.map((w) => ({
      on: !w.alreadyInProfile && w.missing.length === 0 && w.confidence >= 0.6, locked: w.alreadyInProfile, confidence: w.confidence,
      title: w.title ?? '', company: w.company ?? '', employmentType: w.employmentType,
      start: month(w.startDate), end: month(w.endDate), isCurrent: w.isCurrent, description: w.description ?? '',
    })));
    setEdu(draft.education.map((e) => ({
      on: !e.alreadyInProfile && e.missing.length === 0, locked: e.alreadyInProfile, confidence: e.confidence, estimated: e.estimated,
      institution: e.institution ?? '', degree: e.degree ?? '', fieldOfStudy: e.fieldOfStudy ?? '',
      startYear: e.startYear ? String(e.startYear) : '', endYear: e.endYear ? String(e.endYear) : '', grade: e.grade ?? '',
    })));
    setCerts(draft.certifications.map((c) => ({
      on: !c.alreadyInProfile && c.missing.length === 0, locked: c.alreadyInProfile,
      name: c.name, issuingOrg: c.issuingOrg ?? '', issued: month(c.issueDate),
    })));
    setLangs(draft.languages.map((l) => ({ on: !l.alreadyInProfile && !!l.fluency, locked: l.alreadyInProfile, language: l.language, fluency: l.fluency ?? '' })));
    const cur = data?.current;
    setProfile({
      headline: !!draft.headline && !cur?.headline,
      summary: !!draft.summary && !cur?.summary,
      experienceYears: draft.totalExperienceYears !== null && (cur?.experienceYears ?? null) === null,
      highestEducation: !!draft.highestEducation && !cur?.highestEducation,
    });
    setError('');
  }, [draft, data?.current]);

  const problems = useMemo(() => {
    const p: string[] = [];
    work.forEach((w, i) => w.on && workErrors(w).length && p.push(`Job ${i + 1}: ${workErrors(w).join(', ')}`));
    edu.forEach((r, i) => r.on && eduErrors(r).length && p.push(`Education ${i + 1}: ${eduErrors(r).join(', ')}`));
    certs.forEach((c, i) => c.on && certErrors(c).length && p.push(`Certification ${i + 1}: ${certErrors(c).join(', ')}`));
    langs.forEach((l) => l.on && !l.fluency && p.push(`${l.language}: choose a fluency`));
    return p;
  }, [work, edu, certs, langs]);

  const selectedCount = Object.values(skillOn).filter(Boolean).length + work.filter((w) => w.on).length
    + edu.filter((r) => r.on).length + certs.filter((c) => c.on).length + langs.filter((l) => l.on).length
    + Object.values(profile).filter(Boolean).length;

  const handleApply = async () => {
    if (!resumeId || !draft) return;
    const body: ResumeApplyBody = {
      skillIds: Object.entries(skillOn).filter(([, v]) => v).map(([k]) => k),
      work: work.filter((w) => w.on).map((w) => ({
        title: w.title.trim(), company: w.company.trim(), employmentType: w.employmentType,
        startDate: toIso(w.start), isCurrent: w.isCurrent,
        ...(!w.isCurrent && isMonth(w.end) ? { endDate: toIso(w.end) } : {}),
        ...(w.description.trim() ? { description: w.description.trim().slice(0, 1000) } : {}),
      })),
      education: edu.filter((r) => r.on).map((r) => ({
        institution: r.institution.trim(), degree: r.degree.trim(), fieldOfStudy: r.fieldOfStudy.trim(),
        startYear: Number(r.startYear), endYear: Number(r.endYear), ...(r.grade.trim() ? { grade: r.grade.trim().slice(0, 50) } : {}),
      })),
      certifications: certs.filter((c) => c.on).map((c) => ({ name: c.name.trim(), issuingOrg: c.issuingOrg.trim(), issueDate: toIso(c.issued) })),
      languages: langs.filter((l) => l.on && l.fluency).map((l) => ({ language: l.language, fluency: l.fluency as Fluency })),
      profile: {
        ...(profile.headline && draft.headline ? { headline: draft.headline.slice(0, 160) } : {}),
        ...(profile.summary && draft.summary ? { summary: draft.summary.slice(0, 2000) } : {}),
        ...(profile.experienceYears && draft.totalExperienceYears !== null ? { experienceYears: draft.totalExperienceYears } : {}),
        ...(profile.highestEducation && draft.highestEducation ? { highestEducation: draft.highestEducation } : {}),
      },
    };
    try {
      const result = await apply({ id: resumeId, body }).unwrap();
      onApplied(result);
      onClose();
    } catch (err: any) {
      setError(err?.data?.message || 'Could not update your profile. Please check the highlighted fields.');
    }
  };

  const updWork = (i: number, patch: Partial<WorkRow>) => setWork((rows) => rows.map((r, k) => (k === i ? { ...r, ...patch } : r)));
  const updEdu = (i: number, patch: Partial<EduRow>) => setEdu((rows) => rows.map((r, k) => (k === i ? { ...r, ...patch } : r)));
  const updCert = (i: number, patch: Partial<CertRow>) => setCerts((rows) => rows.map((r, k) => (k === i ? { ...r, ...patch } : r)));
  const updLang = (i: number, patch: Partial<LangRow>) => setLangs((rows) => rows.map((r, k) => (k === i ? { ...r, ...patch } : r)));

  return (
    <Dialog open={open} onClose={onClose} fullWidth maxWidth="md" scroll="paper">
      <DialogTitle sx={{ fontWeight: 800, display: 'flex', alignItems: 'center', gap: 1 }}>
        <AutoFixHighIcon color="primary" /> Autofill from résumé
      </DialogTitle>
      <DialogContent dividers>
        {isFetching && !draft && <Box sx={{ textAlign: 'center', py: 6 }}><CircularProgress /></Box>}
        {isError && <Alert severity="error">Could not load the parsed résumé.</Alert>}
        {data && !draft && !isFetching && (
          <Alert severity={data.status === 'FAILED' || data.status === 'NO_TEXT' ? 'warning' : 'info'}>
            {data.status === 'NO_TEXT'
              ? 'This PDF has no selectable text (it looks scanned), so it cannot be read automatically.'
              : data.status === 'FAILED' ? `This résumé could not be read (${data.error}).` : 'Your résumé is still being read. Try again in a few seconds.'}
          </Alert>
        )}

        {draft && (
          <>
            <Alert severity="info" sx={{ mb: 1 }}>
              We read <b>{data?.fileName}</b> and found the items below. Review them, edit anything that&apos;s wrong, and tick what to add.
              Nothing in your profile is removed or overwritten except the fields you tick under &quot;Profile details&quot;.
            </Alert>
            {draft.warnings.map((w) => <Alert key={w} severity="warning" sx={{ mb: 1 }}>{w}</Alert>)}

            {/* Profile details */}
            {(draft.headline || draft.summary || draft.totalExperienceYears !== null || draft.highestEducation) && (
              <>
                <SectionTitle title="Profile details" count={[draft.headline, draft.summary, draft.totalExperienceYears, draft.highestEducation].filter((v) => v !== null && v !== undefined).length} hint="Ticking these replaces the current value." />
                {draft.headline && (
                  <FormControlLabel control={<Checkbox checked={profile.headline} onChange={(e) => setProfile({ ...profile, headline: e.target.checked })} />}
                    label={<Typography variant="body2"><b>Headline:</b> {draft.headline}{data?.current?.headline ? <Typography component="span" variant="caption" color="text.secondary"> (current: {data.current.headline})</Typography> : null}</Typography>} />
                )}
                {draft.totalExperienceYears !== null && (
                  <FormControlLabel control={<Checkbox checked={profile.experienceYears} onChange={(e) => setProfile({ ...profile, experienceYears: e.target.checked })} />}
                    label={<Typography variant="body2"><b>Total experience:</b> {draft.totalExperienceYears} years <Typography component="span" variant="caption" color="text.secondary">(from your job dates, internships excluded{data?.current?.experienceYears !== null && data?.current?.experienceYears !== undefined ? `; current: ${data.current.experienceYears}` : ''})</Typography></Typography>} />
                )}
                {draft.highestEducation && (
                  <FormControlLabel control={<Checkbox checked={profile.highestEducation} onChange={(e) => setProfile({ ...profile, highestEducation: e.target.checked })} />}
                    label={<Typography variant="body2"><b>Highest education:</b> {draft.highestEducation}</Typography>} />
                )}
                {draft.summary && (
                  <FormControlLabel sx={{ alignItems: 'flex-start' }} control={<Checkbox checked={profile.summary} onChange={(e) => setProfile({ ...profile, summary: e.target.checked })} />}
                    label={<Typography variant="body2" sx={{ pt: 1 }}><b>Summary:</b> {draft.summary.length > 280 ? `${draft.summary.slice(0, 280)}…` : draft.summary}</Typography>} />
                )}
              </>
            )}

            {/* Skills */}
            <SectionTitle title="Skills" count={draft.skills.length} hint="Matched to the platform's skill list." />
            <Stack direction="row" flexWrap="wrap" gap={1}>
              {draft.skills.map((s) => (
                <Chip key={s.skillId} label={s.alreadyInProfile ? `${s.name} ✓` : s.name}
                  color={skillOn[s.skillId] ? 'primary' : 'default'} variant={skillOn[s.skillId] ? 'filled' : 'outlined'}
                  disabled={s.alreadyInProfile}
                  title={s.alreadyInProfile ? 'Already in your profile' : `Found in: ${s.sections.join(', ')}`}
                  onClick={() => setSkillOn({ ...skillOn, [s.skillId]: !skillOn[s.skillId] })} />
              ))}
              {draft.skills.length === 0 && <Typography variant="body2" color="text.secondary">No skills from the platform&apos;s list were found.</Typography>}
            </Stack>
            {draft.unmatchedSkills.length > 0 && (
              <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mt: 1 }}>
                Also listed on your résumé but not in our skill list (not added): {draft.unmatchedSkills.join(', ')}
              </Typography>
            )}

            {/* Work */}
            <SectionTitle title="Work experience" count={draft.work.length} />
            {work.map((w, i) => (
              <RowBox key={i} on={w.on} locked={w.locked}>
                <Stack direction="row" alignItems="center" spacing={1} sx={{ mb: 1 }}>
                  <Checkbox checked={w.on} disabled={w.locked} onChange={(e) => updWork(i, { on: e.target.checked })} />
                  <Typography variant="body2" sx={{ fontWeight: 700, flex: 1 }}>{w.title || 'Untitled role'}{w.company ? ` · ${w.company}` : ''}</Typography>
                  {w.locked && <Chip size="small" label="Already in your profile" />}
                  {!w.locked && w.confidence < 0.6 && <Chip size="small" color="warning" label="Please check" />}
                </Stack>
                {!w.locked && (
                  <Grid container spacing={1.5}>
                    <Grid item xs={12} sm={6}><TextField size="small" fullWidth label="Title" value={w.title} onChange={(e) => updWork(i, { title: e.target.value })} error={w.on && !w.title.trim()} /></Grid>
                    <Grid item xs={12} sm={6}><TextField size="small" fullWidth label="Company" value={w.company} onChange={(e) => updWork(i, { company: e.target.value })} error={w.on && !w.company.trim()} /></Grid>
                    <Grid item xs={6} sm={3}><TextField size="small" fullWidth type="month" label="Start" InputLabelProps={{ shrink: true }} value={w.start} onChange={(e) => updWork(i, { start: e.target.value })} error={w.on && !isMonth(w.start)} /></Grid>
                    <Grid item xs={6} sm={3}><TextField size="small" fullWidth type="month" label="End" InputLabelProps={{ shrink: true }} value={w.isCurrent ? '' : w.end} disabled={w.isCurrent} onChange={(e) => updWork(i, { end: e.target.value })} /></Grid>
                    <Grid item xs={6} sm={3}><FormControlLabel control={<Checkbox size="small" checked={w.isCurrent} onChange={(e) => updWork(i, { isCurrent: e.target.checked })} />} label={<Typography variant="body2">Current</Typography>} /></Grid>
                    <Grid item xs={6} sm={3}>
                      <TextField size="small" select fullWidth label="Type" value={w.employmentType} onChange={(e) => updWork(i, { employmentType: e.target.value as EmploymentType })}>
                        <MenuItem value="FULL_TIME">Full-time</MenuItem><MenuItem value="CONTRACT">Contract</MenuItem>
                        <MenuItem value="INTERNSHIP">Internship</MenuItem><MenuItem value="FREELANCE">Freelance</MenuItem>
                      </TextField>
                    </Grid>
                    {w.description && <Grid item xs={12}><TextField size="small" fullWidth multiline maxRows={5} label="Description" value={w.description} onChange={(e) => updWork(i, { description: e.target.value })} /></Grid>}
                  </Grid>
                )}
              </RowBox>
            ))}
            {draft.work.length === 0 && <Typography variant="body2" color="text.secondary">No dated jobs were found in an Experience section.</Typography>}

            {/* Education */}
            <SectionTitle title="Education" count={draft.education.length} />
            {edu.map((r, i) => (
              <RowBox key={i} on={r.on} locked={r.locked}>
                <Stack direction="row" alignItems="center" spacing={1} sx={{ mb: 1 }}>
                  <Checkbox checked={r.on} disabled={r.locked} onChange={(e) => updEdu(i, { on: e.target.checked })} />
                  <Typography variant="body2" sx={{ fontWeight: 700, flex: 1 }}>{r.degree || 'Degree'}{r.institution ? ` · ${r.institution}` : ''}</Typography>
                  {r.locked && <Chip size="small" label="Already in your profile" />}
                </Stack>
                {!r.locked && (
                  <Grid container spacing={1.5}>
                    <Grid item xs={12} sm={6}><TextField size="small" fullWidth label="Institution" value={r.institution} onChange={(e) => updEdu(i, { institution: e.target.value })} error={r.on && !r.institution.trim()} /></Grid>
                    <Grid item xs={12} sm={6}><TextField size="small" fullWidth label="Degree" value={r.degree} onChange={(e) => updEdu(i, { degree: e.target.value })} error={r.on && !r.degree.trim()} /></Grid>
                    <Grid item xs={12} sm={6}><TextField size="small" fullWidth label="Field of study" value={r.fieldOfStudy} onChange={(e) => updEdu(i, { fieldOfStudy: e.target.value })} error={r.on && !r.fieldOfStudy.trim()} helperText={!r.fieldOfStudy ? 'Not found on the résumé' : ''} /></Grid>
                    <Grid item xs={4} sm={2}><TextField size="small" fullWidth label="Start" value={r.startYear} onChange={(e) => updEdu(i, { startYear: e.target.value.replace(/\D/g, '').slice(0, 4) })} error={r.on && !isYear(r.startYear)} helperText={r.estimated.includes('startYear') ? 'Estimated' : ''} /></Grid>
                    <Grid item xs={4} sm={2}><TextField size="small" fullWidth label="End" value={r.endYear} onChange={(e) => updEdu(i, { endYear: e.target.value.replace(/\D/g, '').slice(0, 4) })} error={r.on && !isYear(r.endYear)} helperText={r.estimated.includes('endYear') ? 'Expected' : ''} /></Grid>
                    <Grid item xs={4} sm={2}><TextField size="small" fullWidth label="Grade" value={r.grade} onChange={(e) => updEdu(i, { grade: e.target.value })} /></Grid>
                  </Grid>
                )}
              </RowBox>
            ))}
            {draft.education.length === 0 && <Typography variant="body2" color="text.secondary">No education entries were found.</Typography>}

            {/* Certifications */}
            {certs.length > 0 && (
              <>
                <SectionTitle title="Certifications" count={certs.length} />
                {certs.map((c, i) => (
                  <RowBox key={i} on={c.on} locked={c.locked}>
                    <Stack direction="row" alignItems="center" spacing={1}>
                      <Checkbox checked={c.on} disabled={c.locked} onChange={(e) => updCert(i, { on: e.target.checked })} />
                      {c.locked ? <Typography variant="body2" sx={{ flex: 1 }}>{c.name} <Chip size="small" label="Already in your profile" /></Typography> : (
                        <Grid container spacing={1.5}>
                          <Grid item xs={12} sm={5}><TextField size="small" fullWidth label="Name" value={c.name} onChange={(e) => updCert(i, { name: e.target.value })} error={c.on && !c.name.trim()} /></Grid>
                          <Grid item xs={7} sm={4}><TextField size="small" fullWidth label="Issued by" value={c.issuingOrg} onChange={(e) => updCert(i, { issuingOrg: e.target.value })} error={c.on && !c.issuingOrg.trim()} /></Grid>
                          <Grid item xs={5} sm={3}><TextField size="small" fullWidth type="month" label="Issued" InputLabelProps={{ shrink: true }} value={c.issued} onChange={(e) => updCert(i, { issued: e.target.value })} error={c.on && !isMonth(c.issued)} /></Grid>
                        </Grid>
                      )}
                    </Stack>
                  </RowBox>
                ))}
              </>
            )}

            {/* Languages */}
            {langs.length > 0 && (
              <>
                <SectionTitle title="Languages" count={langs.length} />
                <Stack direction="row" flexWrap="wrap" gap={2}>
                  {langs.map((l, i) => (
                    <Stack key={l.language} direction="row" alignItems="center" spacing={1}>
                      <Checkbox checked={l.on} disabled={l.locked} onChange={(e) => updLang(i, { on: e.target.checked })} />
                      <Typography variant="body2" sx={{ fontWeight: 600 }}>{l.language}</Typography>
                      {l.locked ? <Chip size="small" label="Added" /> : (
                        <TextField size="small" select label="Fluency" value={l.fluency} sx={{ minWidth: 150 }} onChange={(e) => updLang(i, { fluency: e.target.value as Fluency, on: true })}>
                          <MenuItem value="BASIC">Basic</MenuItem><MenuItem value="CONVERSATIONAL">Conversational</MenuItem>
                          <MenuItem value="FLUENT">Fluent</MenuItem><MenuItem value="NATIVE">Native</MenuItem>
                        </TextField>
                      )}
                    </Stack>
                  ))}
                </Stack>
              </>
            )}

            <Divider sx={{ mt: 3 }} />
            <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mt: 1 }}>
              Read automatically with rule-based parsing ({draft.parserVersion}); your résumé is not sent to any AI service.
            </Typography>
          </>
        )}
        {problems.length > 0 && <Alert severity="warning" sx={{ mt: 2 }}>Complete or untick: {problems.join(' · ')}</Alert>}
        {error && <Alert severity="error" sx={{ mt: 2 }}>{error}</Alert>}
      </DialogContent>
      <DialogActions sx={{ px: 3, py: 2 }}>
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="contained" onClick={handleApply} disabled={!draft || isApplying || selectedCount === 0 || problems.length > 0}>
          {isApplying ? 'Adding…' : `Add ${selectedCount} item${selectedCount === 1 ? '' : 's'} to profile`}
        </Button>
      </DialogActions>
    </Dialog>
  );
}
