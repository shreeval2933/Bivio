/**
 * End-to-end flow test + demo-data builder for Bivio.
 *
 * Drives every user journey through the public HTTP API (exactly what the
 * frontend does), asserts each response, and leaves behind a realistic,
 * internally consistent dataset: 3 hiring companies, 6 candidates, full-time
 * roles in every pipeline state, freelance contracts in every escrow state,
 * a resolved dispute, reviews, payouts, chat, support tickets and KYC.
 *
 * Run it against an instance whose outgoing mail is stubbed — verification
 * and reset links are read from that stub's log, and real inboxes must never
 * receive mail for demo addresses:
 *
 *   MAIL_LOG=/path/mail.log PORT=4100 STRIPE_SECRET_KEY= \
 *     node --require ./mailstub.cjs --import tsx src/server.ts
 *   API=http://localhost:4100/api MAIL_LOG=/path/mail.log node scripts/demo-flow.mjs
 *
 * STRIPE_SECRET_KEY is blanked so milestone funding uses the built-in mock
 * gateway; the hosted Stripe Checkout flow needs a manual browser test.
 *
 * Every demo account uses the password below and an @demo.bivio.test address,
 * so the data is easy to find and remove. Refuses to run twice on one DB.
 */
import fs from 'node:fs';

const API = process.env.API || 'http://localhost:4100/api';
const MAIL_LOG = process.env.MAIL_LOG;
const PASSWORD = 'Bivio@2026';
const DOMAIN = 'demo.bivio.test';
const ADMIN = { email: 'admin@bivio.example', password: 'Password123!' };

// ─── tiny test harness ────────────────────────────────────────────────────
const results = [];
let section = '';
const C = { g: '\x1b[32m', r: '\x1b[31m', y: '\x1b[33m', b: '\x1b[34m', x: '\x1b[0m' };
function heading(name) { section = name; console.log(`\n${C.b}━━ ${name} ━━${C.x}`); }
function record(label, ok, detail = '') {
  results.push({ section, label, ok, detail });
  console.log(`  ${ok ? C.g + '✓' : C.r + '✗'}${C.x} ${label}${ok ? '' : `  ${C.y}${detail}${C.x}`}`);
  return ok;
}
function note(msg) { console.log(`  ${C.y}• ${msg}${C.x}`); results.push({ section, label: msg, ok: null }); }

const wait = (ms) => new Promise((r) => setTimeout(r, ms));

async function call(method, path, { token, body, expect, label } = {}) {
  for (let attempt = 0; attempt < 3; attempt++) {
    const res = await fetch(API + path, {
      method,
      headers: { 'Content-Type': 'application/json', ...(token ? { Authorization: `Bearer ${token}` } : {}) },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    const text = await res.text();
    let data; try { data = text ? JSON.parse(text) : null; } catch { data = text; }
    if (res.status === 429 && attempt < 2) { note(`rate-limited on ${path}, waiting 62s`); await wait(62000); continue; }
    if (expect !== undefined) {
      const want = [].concat(expect);
      record(label || `${method} ${path}`, want.includes(res.status),
        `expected ${want.join('/')} got ${res.status}: ${typeof data === 'string' ? data.slice(0, 200) : JSON.stringify(data)?.slice(0, 300)}`);
    }
    return { status: res.status, data };
  }
}

// Mail stub log → newest message to an address
function lastMailTo(email, subjectIncludes) {
  if (!MAIL_LOG || !fs.existsSync(MAIL_LOG)) return null;
  const lines = fs.readFileSync(MAIL_LOG, 'utf8').trim().split('\n').filter(Boolean).map((l) => JSON.parse(l));
  return lines.reverse().find((m) => m.to === email && (!subjectIncludes || m.subject.includes(subjectIncludes))) || null;
}
const tokenFrom = (mail) => mail?.text.match(/token=([^\s&]+)/)?.[1] ?? null;

// Minimal valid one-page PDF, so résumé links open as real documents
function makePdf(lines) {
  const esc = (s) => s.replace(/\\/g, '\\\\').replace(/\(/g, '\\(').replace(/\)/g, '\\)');
  const content = ['BT', '/F1 11 Tf', '14 TL', '56 780 Td',
    ...lines.flatMap((l, i) => [i === 0 ? '/F1 18 Tf' : i === 1 ? '/F1 11 Tf' : '', `(${esc(l)}) Tj T*`]).filter(Boolean), 'ET'].join('\n');
  const objs = [
    '<< /Type /Catalog /Pages 2 0 R >>',
    '<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
    '<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>',
    `<< /Length ${Buffer.byteLength(content)} >>\nstream\n${content}\nendstream`,
    '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>',
  ];
  let pdf = '%PDF-1.4\n'; const offs = [];
  objs.forEach((o, i) => { offs.push(Buffer.byteLength(pdf)); pdf += `${i + 1} 0 obj\n${o}\nendobj\n`; });
  const xref = Buffer.byteLength(pdf);
  pdf += `xref\n0 ${objs.length + 1}\n0000000000 65535 f \n` + offs.map((o) => `${String(o).padStart(10, '0')} 00000 n \n`).join('');
  pdf += `trailer\n<< /Size ${objs.length + 1} /Root 1 0 R >>\nstartxref\n${xref}\n%%EOF\n`;
  return Buffer.from(pdf).toString('base64');
}

const iso = (s) => new Date(s).toISOString();
const days = (n) => new Date(Date.now() + n * 864e5).toISOString();
const skillCache = {};
async function skill(name) {
  if (skillCache[name]) return skillCache[name];
  const { data } = await call('GET', `/skills?q=${encodeURIComponent(name)}`);
  const hit = (data || []).find((s) => s.name === name);
  if (!hit) throw new Error(`Skill not seeded: ${name} — run npm run seed first`);
  return (skillCache[name] = hit.id);
}
const skills = (names) => Promise.all(names.map(skill));

// ─── the cast ─────────────────────────────────────────────────────────────
const RECRUITERS = {
  priya: { fullName: 'Priya Raman', jobTitle: 'Head of Talent Acquisition', contactNumber: '+91 98450 21873',
    company: { name: 'Finlytics Technologies', website: 'https://finlytics.in', industry: 'Fintech',
      description: 'Finlytics builds payment reconciliation and cash-flow forecasting software for 1,200+ Indian SMEs. Series B, 140 people, Bengaluru HQ with remote-friendly engineering.' } },
  arjun: { fullName: 'Arjun Mehta', jobTitle: 'Engineering Manager', contactNumber: '+91 99230 44716',
    company: { name: 'Kirana Cloud', website: 'https://kiranacloud.in', industry: 'Retail SaaS',
      description: 'Kirana Cloud is the inventory, billing and reordering platform for neighbourhood grocery stores. 18,000 stores across Maharashtra, Gujarat and Karnataka run on our POS app.' } },
  neha: { fullName: 'Neha Kapoor', jobTitle: 'Founder & Creative Director', contactNumber: '+91 98201 66390',
    company: { name: 'Pixelloom Studio', website: 'https://pixelloom.studio', industry: 'Design & Branding',
      description: 'Independent brand and product design studio in Mumbai. We partner with early-stage D2C and SaaS founders on identity, websites and launch campaigns.' } },
};

const CANDIDATES = {
  aisha: {
    fullName: 'Aisha Khan', phone: '+91 97412 55803', location: 'Bengaluru, Karnataka',
    headline: 'Senior Backend Engineer · Node.js, PostgreSQL, payments infrastructure',
    summary: 'Six years building high-throughput backend systems in fintech. At Razorleaf I led the rewrite of the settlement engine (Node.js + PostgreSQL) that now reconciles ₹900 Cr a month with zero manual intervention. Comfortable owning services end to end: API design, data modelling, on-call and mentoring.',
    experienceYears: 6, highestEducation: 'B.Tech, Computer Science', currentStatus: 'EMPLOYED', noticePeriod: 'DAYS_60',
    openToFullTime: true, openToFreelance: false,
    skills: [['Node.js', 5, 6], ['PostgreSQL', 5, 6], ['TypeScript', 5, 4], ['Redis', 4, 4], ['Kafka', 4, 3], ['AWS', 4, 4], ['Docker', 4, 5]],
    work: [
      { company: 'Razorleaf Payments', title: 'Senior Software Engineer', employmentType: 'FULL_TIME', startDate: '2022-04-01', isCurrent: true,
        description: 'Tech lead for settlements. Rebuilt the reconciliation engine, cutting nightly batch time from 4h to 18 min. Mentor to four engineers.' },
      { company: 'Zestmoney', title: 'Software Engineer', employmentType: 'FULL_TIME', startDate: '2019-07-01', endDate: '2022-03-31',
        description: 'Built the EMI scheduling and collections APIs; introduced idempotency keys across payment endpoints.' },
    ],
    education: [{ institution: 'National Institute of Technology, Karnataka', degree: 'B.Tech', fieldOfStudy: 'Computer Science and Engineering', startYear: 2015, endYear: 2019, grade: '8.7 CGPA' }],
    languages: [['English', 'FLUENT'], ['Hindi', 'NATIVE'], ['Kannada', 'CONVERSATIONAL']],
    certs: [{ name: 'AWS Certified Solutions Architect – Associate', issuingOrg: 'Amazon Web Services', issueDate: '2023-08-14', expiryDate: '2026-08-14' }],
  },
  rohan: {
    fullName: 'Rohan Iyer', phone: '+91 94440 18295', location: 'Chennai, Tamil Nadu',
    headline: 'Frontend & React Native engineer · ships fast, polished product UI',
    summary: 'Three years building consumer-facing React and React Native apps, plus two years of freelance work for startups on the side. I care about performance budgets, accessible components and clean handoff with designers.',
    experienceYears: 3, highestEducation: 'B.E., Information Technology', currentStatus: 'FREELANCING', noticePeriod: 'DAYS_15',
    openToFullTime: true, openToFreelance: true,
    skills: [['React', 5, 3], ['TypeScript', 4, 3], ['Next.js', 4, 2], ['React Native', 4, 2], ['Tailwind CSS', 4, 2], ['Jest', 3, 2]],
    work: [
      { company: 'Independent', title: 'Freelance Frontend Engineer', employmentType: 'FREELANCE', startDate: '2024-01-01', isCurrent: true,
        description: 'React / React Native projects for six startups: dashboards, onboarding flows, and a Play Store app with 50k installs.' },
      { company: 'Freshworks', title: 'Frontend Engineer', employmentType: 'FULL_TIME', startDate: '2021-08-01', endDate: '2023-12-31',
        description: 'Worked on the Freshdesk agent workspace; moved the ticket list to virtualised rendering (3x faster on large queues).' },
    ],
    education: [{ institution: 'SSN College of Engineering', degree: 'B.E.', fieldOfStudy: 'Information Technology', startYear: 2017, endYear: 2021, grade: '8.2 CGPA' }],
    languages: [['English', 'FLUENT'], ['Tamil', 'NATIVE']],
    portfolio: { bio: 'React and React Native engineer for startups that need production-quality UI quickly. Fixed-price sprints or hourly.', hourlyRate: 1800,
      preferredEngagement: ['FIXED', 'HOURLY'], weeklyCapacity: 'H20_40', githubUrl: 'https://github.com/rohan-iyer-dev', isAvailable: true },
    projects: [{ title: 'Kisan Mandi — farmer price-alert app', role: 'Sole mobile developer', description: 'React Native app sending daily mandi price alerts in Tamil and Telugu. 50k+ installs, 4.6★ on Play Store.', clientName: 'AgriPulse', skills: ['React Native', 'TypeScript'] }],
    services: [{ title: 'React Native bug-fix & performance sprint', description: 'One-week sprint: crash triage, list performance, release build on Play Store.', startingPrice: 45000, deliveryTime: '1 week', skills: ['React Native'] }],
  },
  meera: {
    fullName: 'Meera Nair', phone: '+91 95620 73114', location: 'Kochi, Kerala',
    headline: 'Data Analyst · SQL, Power BI, Python — turning messy ops data into decisions',
    summary: 'Four years as an analyst in retail and logistics. I build the dashboards leadership actually opens every morning, and the SQL models underneath them. Currently freelancing on BI projects while I look for a full-time analytics role.',
    experienceYears: 4, highestEducation: 'M.Sc., Statistics', currentStatus: 'OPEN_TO_WORK', noticePeriod: 'IMMEDIATE',
    openToFullTime: true, openToFreelance: true,
    skills: [['SQL', 5, 4], ['Power BI', 5, 3], ['Python', 4, 4], ['Pandas', 4, 3], ['Tableau', 3, 2], ['PostgreSQL', 3, 2]],
    work: [
      { company: 'Delhivery', title: 'Senior Analyst, Network Planning', employmentType: 'FULL_TIME', startDate: '2022-02-01', endDate: '2025-10-31',
        description: 'Owned the hub-capacity dashboard used in daily ops calls; built the SLA-breach early-warning model.' },
      { company: 'Reliance Retail', title: 'Business Analyst', employmentType: 'FULL_TIME', startDate: '2020-07-01', endDate: '2022-01-31',
        description: 'Store-level sales and shrinkage reporting for 300 stores in South India.' },
    ],
    education: [{ institution: 'Cochin University of Science and Technology', degree: 'M.Sc.', fieldOfStudy: 'Statistics', startYear: 2018, endYear: 2020, grade: 'First Class' }],
    languages: [['English', 'FLUENT'], ['Malayalam', 'NATIVE'], ['Hindi', 'CONVERSATIONAL']],
    portfolio: { bio: 'BI dashboards and SQL modelling for operations teams. Power BI and Metabase.', hourlyRate: 1500,
      preferredEngagement: ['HOURLY', 'FIXED'], weeklyCapacity: 'H20_40', linkedinUrl: 'https://www.linkedin.com/in/meera-nair-analytics', isAvailable: true },
  },
  vikram: {
    fullName: 'Vikram Singh', phone: '+91 98110 39852', location: 'Gurugram, Haryana',
    headline: 'DevOps / Platform Engineer · Kubernetes, Terraform, AWS',
    summary: 'Seven years running production infrastructure. Migrated a 40-service monolith-plus-satellites estate to EKS with Terraform, and cut the AWS bill 31% in the process. I like boring, observable, well-documented platforms.',
    experienceYears: 7, highestEducation: 'B.Tech, Electronics', currentStatus: 'EMPLOYED', noticePeriod: 'DAYS_30',
    openToFullTime: true, openToFreelance: false,
    skills: [['Kubernetes', 5, 5], ['Terraform', 5, 5], ['AWS', 5, 7], ['Docker', 5, 7], ['CI/CD', 4, 6], ['Linux', 5, 7], ['Go', 3, 2]],
    work: [
      { company: 'Cars24', title: 'Lead DevOps Engineer', employmentType: 'FULL_TIME', startDate: '2021-05-01', isCurrent: true,
        description: 'Platform team lead. EKS migration, GitOps with Argo CD, SLO-based alerting.' },
      { company: 'Infosys', title: 'Systems Engineer', employmentType: 'FULL_TIME', startDate: '2018-07-01', endDate: '2021-04-30',
        description: 'Linux administration and CI pipelines for a European banking client.' },
    ],
    education: [{ institution: 'Guru Gobind Singh Indraprastha University', degree: 'B.Tech', fieldOfStudy: 'Electronics and Communication', startYear: 2014, endYear: 2018 }],
    languages: [['English', 'FLUENT'], ['Hindi', 'NATIVE'], ['Punjabi', 'NATIVE']],
    certs: [{ name: 'Certified Kubernetes Administrator (CKA)', issuingOrg: 'The Linux Foundation', issueDate: '2024-02-10', expiryDate: '2027-02-10' }],
  },
  sana: {
    fullName: 'Sana Sheikh', phone: '+91 99675 20481', location: 'Mumbai, Maharashtra',
    headline: 'Product & Brand Designer · Figma, design systems, landing pages that convert',
    summary: 'Independent designer for five years. I have shipped brand identities and marketing sites for 30+ D2C and SaaS startups, and I build in Webflow when the client wants to own their site.',
    experienceYears: 5, highestEducation: 'B.Des, Communication Design', currentStatus: 'FREELANCING', noticePeriod: 'IMMEDIATE',
    openToFullTime: false, openToFreelance: true,
    skills: [['Figma', 5, 5], ['UI/UX Design', 5, 5], ['Adobe Illustrator', 4, 5], ['Webflow', 4, 3]],
    work: [{ company: 'Independent', title: 'Freelance Product Designer', employmentType: 'FREELANCE', startDate: '2020-09-01', isCurrent: true,
      description: 'Brand, web and product design for early-stage startups.' }],
    education: [{ institution: 'MIT Institute of Design, Pune', degree: 'B.Des', fieldOfStudy: 'Communication Design', startYear: 2016, endYear: 2020 }],
    languages: [['English', 'FLUENT'], ['Hindi', 'NATIVE'], ['Urdu', 'NATIVE']],
    portfolio: { bio: 'Brand and product designer. Figma-first, Webflow builds, design systems that developers like.', hourlyRate: 2200,
      preferredEngagement: ['FIXED'], weeklyCapacity: 'H20_40', portfolioUrl: 'https://www.behance.net/sanasheikh-design', isAvailable: true },
    projects: [{ title: 'Chai Point — loyalty app redesign', role: 'Lead designer', description: 'Redesigned the order-ahead and loyalty flows; checkout completion up 22% after launch.', clientName: 'Chai Point', skills: ['Figma', 'UI/UX Design'] }],
    services: [{ title: 'Landing page design + Webflow build', description: 'Conversion-focused landing page: wireframe, visual design and responsive Webflow build.', startingPrice: 55000, deliveryTime: '2-3 weeks', skills: ['Figma', 'Webflow'] }],
  },
  kabir: {
    fullName: 'Kabir Das', phone: '+91 90510 87426', location: 'Kolkata, West Bengal',
    headline: 'Junior Full-Stack Developer · React, Node.js',
    summary: 'Graduated in 2024 and spent the last year at an edtech startup building admin panels in React and Express. Looking for a team where I can grow into backend work.',
    experienceYears: 1, highestEducation: 'B.Tech, Computer Science', currentStatus: 'OPEN_TO_WORK', noticePeriod: 'IMMEDIATE',
    openToFullTime: true, openToFreelance: true,
    skills: [['React', 3, 1], ['Node.js', 3, 1], ['Express.js', 3, 1], ['MongoDB', 2, 1], ['SQL', 2, 1]],
    work: [{ company: 'Classplus', title: 'Associate Software Engineer', employmentType: 'FULL_TIME', startDate: '2024-08-01', endDate: '2025-11-30',
      description: 'Internal admin tools for course operations teams.' }],
    education: [{ institution: 'Heritage Institute of Technology', degree: 'B.Tech', fieldOfStudy: 'Computer Science', startYear: 2020, endYear: 2024, grade: '7.9 CGPA' }],
    languages: [['English', 'FLUENT'], ['Bengali', 'NATIVE'], ['Hindi', 'FLUENT']],
  },
};

const emailOf = (key, who) => `${who.fullName.toLowerCase().replace(/\s+/g, '.')}@${DOMAIN}`;

// ─── run ──────────────────────────────────────────────────────────────────
const T = {}; // tokens
const U = {}; // user ids
const P = {}; // candidate profile ids

async function main() {
  heading('0. Health & pre-flight');
  const h = await call('GET', '/../health');
  record('GET /health', h.status === 200);
  const pre = await call('POST', '/auth/login', { body: { email: emailOf('aisha', CANDIDATES.aisha), password: PASSWORD } });
  if (pre.status === 200 && process.env.FORCE !== '1') {
    console.log(`${C.r}Demo data already exists on this database (aisha.khan@${DOMAIN} logs in). Aborting so nothing is duplicated.${C.x}`);
    process.exit(2);
  }
  if (!MAIL_LOG) { console.log(`${C.r}MAIL_LOG is required (verification tokens are read from the stubbed mail log).${C.x}`); process.exit(2); }

  // ── 1. AUTH ────────────────────────────────────────────────────────────
  heading('1. Auth — register, verify email, log in');
  const adm = await call('POST', '/auth/login', { body: ADMIN, expect: 200, label: 'Admin logs in' });
  T.admin = adm.data?.accessToken;

  for (const [key, r] of Object.entries(RECRUITERS)) {
    const res = await call('POST', '/auth/register', { expect: 201, label: `Register recruiter ${r.fullName} (${r.company.name})`,
      body: { fullName: r.fullName, email: emailOf(key, r), password: PASSWORD, role: 'RECRUITER', jobTitle: r.jobTitle, companyName: r.company.name, contactNumber: r.contactNumber } });
    U[key] = res.data?.user?.id;
  }
  for (const [key, c] of Object.entries(CANDIDATES)) {
    const res = await call('POST', '/auth/register', { expect: 201, label: `Register candidate ${c.fullName}`,
      body: { fullName: c.fullName, email: emailOf(key, c), password: PASSWORD, role: 'CANDIDATE' } });
    U[key] = res.data?.user?.id;
  }
  await call('POST', '/auth/register', { expect: 409, label: 'Duplicate email is rejected',
    body: { fullName: 'Aisha Khan', email: emailOf('aisha', CANDIDATES.aisha), password: PASSWORD, role: 'CANDIDATE' } });
  await call('POST', '/auth/register', { expect: [400, 422], label: 'Short password is rejected',
    body: { fullName: 'Test Person', email: `short.pw@${DOMAIN}`, password: 'abc', role: 'CANDIDATE' } });

  const unv = await call('POST', '/auth/login', { body: { email: emailOf('kabir', CANDIDATES.kabir), password: PASSWORD }, expect: 401, label: 'Unverified account cannot log in' });
  record('…and the error tells the user to verify email', /verify/i.test(JSON.stringify(unv.data)));

  const everyone = { ...RECRUITERS, ...CANDIDATES };
  for (const [key, p] of Object.entries(everyone)) {
    const mail = lastMailTo(emailOf(key, p), 'Verify');
    const token = tokenFrom(mail);
    if (!record(`Verification email sent to ${p.fullName}`, !!token, 'no verify mail found in stub log')) continue;
    await call('POST', '/auth/verify-email', { body: { token }, expect: 200, label: `Verify email — ${p.fullName}` });
  }
  await call('POST', '/auth/verify-email', { body: { token: 'not-a-real-token' }, expect: [400, 401, 422], label: 'Garbage verification token is rejected' });
  await call('POST', '/auth/resend-verification', { body: { email: emailOf('aisha', CANDIDATES.aisha) }, expect: [400, 422], label: 'Resend verification on an already-verified account is refused' });

  for (const [key, p] of Object.entries(everyone)) {
    const res = await call('POST', '/auth/login', { body: { email: emailOf(key, p), password: PASSWORD }, expect: 200, label: `Login — ${p.fullName}` });
    T[key] = res.data?.accessToken;
  }
  await call('POST', '/auth/login', { body: { email: emailOf('aisha', CANDIDATES.aisha), password: 'wrong-password' }, expect: 401, label: 'Wrong password is rejected' });
  const me = await call('GET', '/me', { token: T.priya, expect: 200, label: 'GET /me returns the session user' });
  record('/me has the right role', me.data?.role === 'RECRUITER');

  // forgot / reset password round-trip (Kabir)
  await call('POST', '/auth/forgot-password', { body: { email: emailOf('kabir', CANDIDATES.kabir) }, expect: 200, label: 'Forgot password' });
  await call('POST', '/auth/forgot-password', { body: { email: `nobody@${DOMAIN}` }, expect: 200, label: 'Forgot password does not reveal unknown emails' });
  const resetTok = tokenFrom(lastMailTo(emailOf('kabir', CANDIDATES.kabir), 'Reset'));
  if (record('Reset email delivered with a token', !!resetTok)) {
    await call('POST', '/auth/reset-password', { body: { token: resetTok, password: 'Kabir#Reset2026' }, expect: 200, label: 'Reset password with emailed token' });
    await call('POST', '/auth/login', { body: { email: emailOf('kabir', CANDIDATES.kabir), password: 'Kabir#Reset2026' }, expect: 200, label: 'Login with the new password' });
    const rr = await call('POST', '/auth/reset-password', { body: { token: resetTok, password: PASSWORD } });
    record('Reset token is single-use (second use rejected)', rr.status !== 200, `second use returned ${rr.status} — token can be replayed until it expires`);
    if (rr.status === 200) note('Kabir password restored via replayed token');
    else {
      // put Kabir back on the shared demo password through a fresh reset
      await call('POST', '/auth/forgot-password', { body: { email: emailOf('kabir', CANDIDATES.kabir) } });
      await call('POST', '/auth/reset-password', { body: { token: tokenFrom(lastMailTo(emailOf('kabir', CANDIDATES.kabir), 'Reset')), password: PASSWORD } });
    }
  }

  // ── 2. PROFILES ────────────────────────────────────────────────────────
  heading('2. Profiles — candidates, freelance portfolios, recruiters & companies');
  for (const [key, c] of Object.entries(CANDIDATES)) {
    const t = T[key];
    const prof = await call('PATCH', '/candidates/me', { token: t, expect: 200, label: `${c.fullName}: basic profile`,
      body: { phone: c.phone, headline: c.headline, summary: c.summary, location: c.location, experienceYears: c.experienceYears,
        highestEducation: c.highestEducation, currentStatus: c.currentStatus, noticePeriod: c.noticePeriod,
        openToFullTime: c.openToFullTime, openToFreelance: c.openToFreelance } });
    const skillIds = await skills(c.skills.map((s) => s[0]));
    await call('PUT', '/candidates/me/skills', { token: t, expect: 200, label: `${c.fullName}: skills`,
      body: { skills: c.skills.map(([, prof, yrs], i) => ({ skillId: skillIds[i], proficiency: prof, yearsOfExperience: yrs })) } });
    await call('PUT', '/candidates/me/work-experience', { token: t, expect: 200, label: `${c.fullName}: work history`,
      body: { entries: c.work.map((w) => ({ ...w, startDate: iso(w.startDate), ...(w.endDate ? { endDate: iso(w.endDate) } : {}), isCurrent: !!w.isCurrent })) } });
    await call('PUT', '/candidates/me/education', { token: t, expect: 200, label: `${c.fullName}: education`, body: { entries: c.education } });
    await call('PUT', '/candidates/me/languages', { token: t, expect: 200, label: `${c.fullName}: languages`,
      body: { entries: c.languages.map(([language, fluency]) => ({ language, fluency })) } });
    if (c.certs) await call('PUT', '/candidates/me/certifications', { token: t, expect: 200, label: `${c.fullName}: certifications`,
      body: { entries: c.certs.map((x) => ({ ...x, issueDate: iso(x.issueDate), ...(x.expiryDate ? { expiryDate: iso(x.expiryDate) } : {}) })) } });

    // résumé: real PDF uploaded through the same endpoint the UI uses
    const fileName = `${c.fullName.replace(/\s+/g, '_')}_Resume.pdf`;
    const b64 = makePdf([c.fullName, `${c.location}  |  ${c.phone}  |  ${emailOf(key, c)}`, '', c.headline, '', ...c.summary.match(/.{1,95}(\s|$)/g).map((s) => s.trim()),
      '', 'EXPERIENCE', ...c.work.map((w) => `${w.title}, ${w.company} (${w.startDate.slice(0, 4)} - ${w.isCurrent ? 'present' : w.endDate.slice(0, 4)})`),
      '', 'EDUCATION', ...c.education.map((e) => `${e.degree} ${e.fieldOfStudy}, ${e.institution} (${e.endYear})`),
      '', 'SKILLS', c.skills.map((s) => s[0]).join(', ')]);
    const up = await call('POST', '/candidates/me/resumes/upload-file', { token: t, expect: 200, label: `${c.fullName}: upload résumé PDF`, body: { fileName, base64Data: b64 } });
    if (up.data?.fileUrl) {
      await call('POST', '/candidates/me/resumes', { token: t, expect: [200, 201], label: `${c.fullName}: register résumé`,
        body: { fileUrl: up.data.fileUrl, fileName, mimeType: 'application/pdf', sizeBytes: Buffer.from(b64, 'base64').length } });
    }
    const got = await call('GET', '/candidates/me', { token: t, expect: 200, label: `${c.fullName}: profile reads back` });
    P[key] = got.data?.id;
    record(`${c.fullName}: headline persisted`, got.data?.headline === c.headline);

    if (c.portfolio) {
      await call('PUT', '/candidates/me/portfolio', { token: t, expect: 200, label: `${c.fullName}: freelance portfolio`, body: { ...c.portfolio, currency: 'INR', availableFrom: days(0) } });
      for (const pr of c.projects || []) {
        await call('POST', '/candidates/me/portfolio/projects', { token: t, expect: [200, 201], label: `${c.fullName}: portfolio project “${pr.title}”`,
          body: { title: pr.title, role: pr.role, description: pr.description, clientName: pr.clientName, isFeatured: true, skillIds: await skills(pr.skills) } });
      }
      for (const sv of c.services || []) {
        await call('POST', '/candidates/me/portfolio/services', { token: t, expect: [200, 201], label: `${c.fullName}: service “${sv.title}”`,
          body: { title: sv.title, description: sv.description, startingPrice: sv.startingPrice, deliveryTime: sv.deliveryTime, skillIds: await skills(sv.skills) } });
      }
    }
  }
  await call('PATCH', '/candidates/me', { token: T.aisha, body: { experienceYears: 99 }, expect: [400, 422], label: 'Profile validation rejects experienceYears = 99' });

  for (const [key, r] of Object.entries(RECRUITERS)) {
    await call('PATCH', '/recruiters/me', { token: T[key], expect: 200, label: `${r.fullName}: recruiter profile`, body: { designation: r.jobTitle, phone: r.contactNumber } });
    await call('PATCH', '/recruiters/me/company', { token: T[key], expect: 200, label: `${r.company.name}: company details`, body: r.company });
  }
  await call('GET', '/recruiters/me', { token: T.aisha, expect: 403, label: 'Candidate cannot read recruiter endpoints' });

  // KYC: Priya (approve later), Neha (needs more info later), Arjun (left pending)
  for (const key of ['priya', 'neha', 'arjun']) {
    const r = RECRUITERS[key];
    const doc = makePdf([`${r.company.name} — Certificate of Incorporation`, 'Ministry of Corporate Affairs, Government of India', '', `Company: ${r.company.name}`, `Authorised signatory: ${r.fullName}`, '(demo document)']);
    const up = await call('POST', '/jobs/upload-file', { token: T[key], body: { fileName: `${r.company.name.replace(/\s+/g, '_')}_COI.pdf`, base64Data: doc } });
    const url = up.data?.fileUrl || `https://files.${DOMAIN}/${key}-coi.pdf`;
    await call('POST', '/recruiters/me/kyc', { token: T[key], expect: [200, 201], label: `${r.company.name}: submit business KYC`,
      body: { kycType: 'BUSINESS', documents: [{ fileUrl: url, fileName: 'Certificate_of_Incorporation.pdf', mimeType: 'application/pdf', sizeBytes: Buffer.from(doc, 'base64').length }] } });
  }

  // ── 3. JOBS ────────────────────────────────────────────────────────────
  heading('3. Jobs — full-time wizard, posting-fee gate, freelance projects');
  const J = {};
  const STAGES_ENG = [
    { name: 'Online Assessment', stageType: 'OA', automationLink: 'https://www.hackerrank.com/test/finlytics-backend',
      emailSubject: 'Next step: {{jobTitle}} assessment', emailBodyTemplate: 'Hi {{candidateName}},\n\nThanks for applying to {{jobTitle}}. Please complete the 75-minute assessment within 3 days: {{link}}\n\nGood luck!' },
    { name: 'Technical Interview', stageType: 'INTERVIEW', emailSubject: 'Technical interview — {{jobTitle}}', emailBodyTemplate: 'Hi {{candidateName}},\n\nYou have moved to the technical interview for {{jobTitle}}. We will send a calendar invite shortly.' },
    { name: 'Hiring Manager Round', stageType: 'CUSTOM' },
  ];
  const STAGES_SIMPLE = [
    { name: 'Technical Interview', stageType: 'INTERVIEW', emailSubject: 'Interview — {{jobTitle}}', emailBodyTemplate: 'Hi {{candidateName}},\n\nWe would like to interview you for {{jobTitle}}. Expect a calendar invite shortly.' },
    { name: 'Culture & Values Chat', stageType: 'CUSTOM' },
  ];
  const FT_WEIGHTS = { skillWeight: 40, experienceWeight: 25, educationWeight: 10, domainWeight: 15, practicalFitWeight: 10 };
  const FL_WEIGHTS = { skillWeight: 35, portfolioWeight: 30, rateFitWeight: 15, trackRecordWeight: 15, availabilityWeight: 5 };

  async function fullTime(owner, key, spec, stages) {
    const res = await call('POST', '/jobs', { token: T[owner], expect: 201, label: `Create draft: ${spec.title}`,
      body: { jobType: 'FULL_TIME', employmentType: 'FULL_TIME', currency: 'INR', salaryVisible: true, ...spec,
        skillIds: await skills(spec.skillIds), mandatorySkillIds: await skills(spec.mandatorySkillIds) } });
    const id = res.data?.id; J[key] = { id };
    const st = await call('POST', `/jobs/${id}/stages`, { token: T[owner], expect: 200, label: `${spec.title}: hiring stages`, body: { stages } });
    J[key].stages = Object.fromEntries((st.data || []).map((s) => [s.name, s.id]));
    await call('PUT', `/jobs/${id}/weightage`, { token: T[owner], expect: 200, label: `${spec.title}: AI weightage`, body: FT_WEIGHTS });
    return id;
  }

  const seniorBackend = await fullTime('priya', 'seniorBackend', {
    title: 'Senior Backend Engineer — Payments', location: 'Bengaluru (Hybrid, 3 days in office)', department: 'Engineering',
    description: 'Own the services that move money for 1,200 SME customers: payment ingestion, reconciliation and payouts. You will design APIs, model ledgers in PostgreSQL, and lead a pod of three engineers.',
    responsibilities: '• Design and ship idempotent payment APIs\n• Own the reconciliation engine and its SLOs\n• Mentor two mid-level engineers\n• Participate in a light on-call rotation (1 week in 5)',
    experienceLevel: 'SENIOR', salaryMin: 3200000, salaryMax: 4500000, minExperienceYears: 5, maxExperienceYears: 9, minEducationLevel: 'BACHELORS',
    noticePeriodPreference: 'DAYS_60', vacancies: 2, benefits: ['Health insurance for family (₹10L cover)', 'ESOPs', '₹50k annual learning budget', 'Home-office setup allowance'],
    deadline: days(30), skillIds: ['Node.js', 'PostgreSQL', 'TypeScript', 'Kafka', 'AWS'], mandatorySkillIds: ['Node.js', 'PostgreSQL'], internalJobCode: 'FIN-ENG-112',
  }, STAGES_ENG);

  await call('PUT', `/jobs/${seniorBackend}/weightage`, { token: T.priya, expect: 422, label: 'Weightage that does not sum to 100 is rejected', body: { skillWeight: 50, experienceWeight: 30 } });
  await call('POST', `/jobs/${seniorBackend}/publish`, { token: T.priya, expect: 402, label: 'Publish blocked until the one-time posting fee is paid' });
  await call('POST', `/jobs/${seniorBackend}/publish`, { token: T.arjun, expect: [403, 404], label: "Another recruiter cannot publish Priya's job" });

  for (const key of ['priya', 'arjun', 'neha']) {
    const fee = await call('POST', '/recruiters/me/posting-fee/confirm', { token: T[key], expect: 200, label: `${RECRUITERS[key].fullName}: posting fee confirmed`, body: { sessionId: `mock_demo_${key}_${Date.now()}` } });
    if (key === 'priya') record('SECURITY: posting fee should NOT be accepted from a client-chosen "mock_" session id', fee.status !== 200,
      'server marked the fee paid with no payment — any recruiter can skip the fee');
  }
  await call('POST', `/jobs/${seniorBackend}/publish`, { token: T.priya, expect: 200, label: 'Publish succeeds after fee' });
  await call('POST', `/jobs/${seniorBackend}/publish`, { token: T.priya, expect: 409, label: 'Re-publishing an OPEN job is rejected' });

  const frontend = await fullTime('priya', 'frontend', {
    title: 'Frontend Engineer (React)', location: 'Bengaluru / Remote (India)', isRemote: true, department: 'Engineering',
    description: 'Build the dashboards our SME customers use every day to see cash-flow forecasts. React, TypeScript and a strong eye for data-dense UI.',
    responsibilities: '• Build and maintain the forecasting dashboard\n• Own our component library and its accessibility\n• Work directly with product design',
    experienceLevel: 'MID', salaryMin: 1600000, salaryMax: 2400000, minExperienceYears: 2, maxExperienceYears: 5, minEducationLevel: 'ANY',
    noticePeriodPreference: 'DAYS_30', vacancies: 1, benefits: ['Health insurance', 'ESOPs', 'Remote-first'], deadline: days(21),
    skillIds: ['React', 'TypeScript', 'Next.js', 'Jest'], mandatorySkillIds: ['React', 'TypeScript'],
  }, STAGES_SIMPLE);
  await call('POST', `/jobs/${frontend}/publish`, { token: T.priya, expect: 200, label: 'Publish: Frontend Engineer' });

  const devops = await fullTime('arjun', 'devops', {
    title: 'DevOps Engineer — Platform', location: 'Pune (Hybrid)', department: 'Platform',
    description: 'Run the infrastructure behind 18,000 grocery stores’ point-of-sale. You will own our EKS clusters, Terraform estate and the CI/CD that ships the POS app twice a week.',
    responsibilities: '• Own EKS clusters and Terraform modules\n• Improve CI/CD lead time\n• Define SLOs and alerting with the app teams',
    experienceLevel: 'SENIOR', salaryMin: 2600000, salaryMax: 3600000, minExperienceYears: 5, minEducationLevel: 'BACHELORS',
    noticePeriodPreference: 'DAYS_30', vacancies: 1, benefits: ['Health insurance', 'Annual bonus', 'Relocation support to Pune'], deadline: days(25),
    skillIds: ['Kubernetes', 'Terraform', 'AWS', 'CI/CD', 'Linux'], mandatorySkillIds: ['Kubernetes', 'Terraform'],
  }, STAGES_SIMPLE);
  await call('POST', `/jobs/${devops}/publish`, { token: T.arjun, expect: 200, label: 'Publish: DevOps Engineer' });

  const analyst = await fullTime('arjun', 'analyst', {
    title: 'Data Analyst — Store Growth', location: 'Pune / Remote', isRemote: true, department: 'Growth',
    description: 'Help us understand why some kirana stores reorder twice as often as others. SQL-heavy role building the metrics layer and dashboards for the growth and sales teams.',
    responsibilities: '• Own the store-health dashboard\n• Build SQL models for reorder and churn metrics\n• Partner with sales leads on weekly reviews',
    experienceLevel: 'MID', salaryMin: 1200000, salaryMax: 1800000, minExperienceYears: 2, minEducationLevel: 'BACHELORS',
    noticePeriodPreference: 'DAYS_30', vacancies: 1, benefits: ['Health insurance', 'Remote-friendly'], deadline: days(20),
    skillIds: ['SQL', 'Power BI', 'Python'], mandatorySkillIds: ['SQL'],
  }, STAGES_SIMPLE);
  await call('POST', `/jobs/${analyst}/publish`, { token: T.arjun, expect: 200, label: 'Publish: Data Analyst' });

  async function freelance(owner, key, spec) {
    const res = await call('POST', '/jobs', { token: T[owner], expect: 201, label: `Create freelance project: ${spec.title}`,
      body: { jobType: 'FREELANCE', currency: 'INR', ...spec, skillIds: await skills(spec.skillIds), mandatorySkillIds: [] } });
    const id = res.data?.id; J[key] = { id };
    await call('PUT', `/jobs/${id}/weightage`, { token: T[owner], expect: 200, label: `${spec.title}: weightage`, body: FL_WEIGHTS });
    await call('POST', `/jobs/${id}/publish`, { token: T[owner], expect: 200, label: `Publish: ${spec.title}` });
    return id;
  }
  const landing = await freelance('neha', 'landing', {
    title: 'Landing page redesign for a D2C skincare brand', location: 'Remote', isRemote: true,
    description: 'Our client, an Ayurvedic skincare brand launching on Nykaa, needs a new landing page before their January campaign. Brand guidelines exist; we need wireframes, high-fidelity design and a Webflow build.',
    deliverables: ['Wireframes for desktop and mobile', 'High-fidelity Figma designs', 'Responsive Webflow build with CMS for testimonials'],
    budgetType: 'FIXED', budget: 72000, freelanceExperienceLevel: 'EXPERT', projectLengthEstimate: 'W1_4', skillIds: ['Figma', 'UI/UX Design', 'Webflow'], proposalDeadline: days(10),
  });
  const deck = await freelance('neha', 'deck', {
    title: 'Investor pitch deck design (14 slides)', location: 'Remote', isRemote: true,
    description: 'Redesign a seed-round pitch deck for a climate-tech founder. Content is final; we need a clean visual system, charts and a one-page teaser version.',
    deliverables: ['14-slide deck in Figma and PDF', 'One-page teaser'], budgetType: 'FIXED', budget: 28000,
    freelanceExperienceLevel: 'INTERMEDIATE', projectLengthEstimate: 'UNDER_1_WEEK', skillIds: ['Figma', 'Adobe Illustrator'],
  });
  const rnSprint = await freelance('arjun', 'rnSprint', {
    title: 'React Native POS app — crash fixes & offline sync sprint', location: 'Remote', isRemote: true,
    description: 'Our React Native POS app crashes on low-end Android devices when the product list exceeds 5,000 SKUs, and offline bills sometimes fail to sync. Two-milestone sprint to fix both.',
    deliverables: ['Crash-free product list on 2GB RAM devices', 'Reliable offline-to-online bill sync with tests'], budgetType: 'FIXED', budget: 120000,
    freelanceExperienceLevel: 'EXPERT', projectLengthEstimate: 'W1_4', skillIds: ['React Native', 'TypeScript'],
  });
  const metabase = await freelance('priya', 'metabase', {
    title: 'Collections dashboard in Power BI', location: 'Remote', isRemote: true,
    description: 'Build a Power BI dashboard for our collections team: ageing buckets, promise-to-pay tracking and agent performance, sourced from our PostgreSQL read replica.',
    deliverables: ['Power BI report with 4 pages', 'Documented SQL views', 'Handover session with the collections lead'], budgetType: 'HOURLY', budget: 1600,
    freelanceExperienceLevel: 'INTERMEDIATE', projectLengthEstimate: 'W1_4', skillIds: ['Power BI', 'SQL'],
  });

  await call('POST', '/jobs', { token: T.priya, expect: [400, 422], label: 'Job with salaryMin > salaryMax is rejected',
    body: { jobType: 'FULL_TIME', title: 'Invalid salary range', description: 'This description is long enough to pass.', skillIds: [await skill('SQL')], employmentType: 'FULL_TIME', experienceLevel: 'MID', salaryMin: 2000000, salaryMax: 1000000, minExperienceYears: 1, minEducationLevel: 'ANY' } });
  await call('POST', '/jobs', { token: T.aisha, expect: 403, label: 'Candidate cannot create jobs',
    body: { jobType: 'FREELANCE', title: 'Nope', description: 'Candidates should not be able to post jobs.', skillIds: [await skill('SQL')], deliverables: ['x'], budgetType: 'FIXED', budget: 1000, freelanceExperienceLevel: 'ENTRY', projectLengthEstimate: 'UNDER_1_WEEK' } });

  const pub = await call('GET', '/jobs?limit=50', { expect: 200, label: 'Public job listing (logged out)' });
  const titles = (pub.data?.data || []).map((j) => j.title);
  record('Public listing contains all 8 demo jobs', ['Senior Backend Engineer — Payments', 'Frontend Engineer (React)', 'DevOps Engineer — Platform', 'Data Analyst — Store Growth',
    'Landing page redesign for a D2C skincare brand', 'Investor pitch deck design (14 slides)', 'React Native POS app — crash fixes & offline sync sprint', 'Collections dashboard in Power BI'].every((t) => titles.includes(t)), `got: ${titles.join(' | ')}`);
  await call('GET', `/jobs/${seniorBackend}`, { expect: 200, label: 'Job detail (logged out)' });
  const rj = await call('GET', '/recruiter/jobs', { token: T.priya, expect: 200, label: "Recruiter's own job list" });
  const rjList = Array.isArray(rj.data) ? rj.data : rj.data?.data || [];
  record("Priya's list contains only Finlytics jobs", rjList.length >= 3 && rjList.every((j) => !['DevOps Engineer — Platform', 'Data Analyst — Store Growth'].includes(j.title)));

  // ── 4. HIRING ──────────────────────────────────────────────────────────
  heading('4. Full-time hiring — apply, pipeline, interviews, offers');
  await call('POST', `/jobs/${seniorBackend}/apply`, { token: T.aisha, expect: 409, label: 'Apply blocked before candidate profile fee' });
  for (const key of ['aisha', 'rohan', 'meera', 'vikram', 'kabir']) {
    await call('POST', '/candidates/me/profile-fee/confirm', { token: T[key], expect: 200, label: `${CANDIDATES[key].fullName}: profile fee`, body: { sessionId: `mock_demo_fee_${key}_${Date.now()}` } });
  }
  const A = {};
  const apply = async (who, jobKey, coverNote) => {
    const r = await call('POST', `/jobs/${J[jobKey].id}/apply`, { token: T[who], expect: 201, label: `${CANDIDATES[who].fullName} applies → ${jobKey}`, body: { coverNote } });
    return (A[`${who}:${jobKey}`] = r.data?.id);
  };
  await apply('aisha', 'seniorBackend', 'I have spent three years on settlement and reconciliation systems at Razorleaf, which looks very close to what your payments pod owns. Happy to walk through the ledger design we used.');
  await call('POST', `/jobs/${seniorBackend}/apply`, { token: T.aisha, expect: 409, label: 'Duplicate application is rejected', body: {} });
  await apply('kabir', 'seniorBackend', 'I know this is a senior role, but I am eager to learn payments engineering.');
  await apply('rohan', 'frontend', 'I have built data-dense dashboards at Freshworks and care a lot about accessible components. Your forecasting UI sounds like a great fit.');
  await apply('kabir', 'frontend', 'I have a year of React experience building admin panels.');
  await apply('vikram', 'devops', 'I led an EKS + Terraform migration at Cars24 at a similar scale — 40 services, twice-weekly mobile releases.');
  await apply('meera', 'analyst', 'Store-level retail analytics is exactly what I did at Reliance Retail; reorder-frequency modelling is a problem I would love to dig into.');
  await apply('kabir', 'analyst', 'I enjoy SQL and would like to move into analytics.');
  await call('POST', `/jobs/${landing}/apply`, { token: T.rohan, expect: [400, 422], label: 'Cannot "apply" to a freelance project (proposals only)', body: {} });

  // Aisha: full pipeline → hired
  const sb = J.seniorBackend.stages;
  const aApp = A['aisha:seniorBackend'];
  await call('PATCH', `/applications/${aApp}/stage`, { token: T.priya, expect: 200, label: 'Aisha → Online Assessment', body: { toStageId: sb['Online Assessment'], note: 'Strong CV, fast-track to OA' } });
  record('OA invitation email sent to Aisha', !!lastMailTo(emailOf('aisha', CANDIDATES.aisha), 'assessment'));
  await call('PATCH', `/applications/${aApp}/stage`, { token: T.priya, expect: 200, label: 'Aisha → Technical Interview', body: { toStageId: sb['Technical Interview'], note: 'OA score 92/100' } });
  const iv1 = await call('POST', `/applications/${aApp}/interviews`, { token: T.priya, expect: 201, label: 'Schedule technical interview (online)',
    body: { hiringStageId: sb['Technical Interview'], interviewerId: U.priya, scheduledAt: days(-3), durationMinutes: 60, mode: 'ONLINE', meetingLink: 'https://meet.google.com/fin-tech-int', agendaNotes: 'System design: ledger for multi-currency settlements; 20 min code review.' } });
  await call('POST', `/applications/${aApp}/interviews`, { token: T.priya, expect: [400, 422], label: 'Online interview without a meeting link is rejected',
    body: { interviewerId: U.priya, scheduledAt: days(5), mode: 'ONLINE' } });
  if (iv1.data?.id) {
    await call('PATCH', `/interviews/${iv1.data.id}/candidate-respond`, { token: T.aisha, expect: 200, label: 'Aisha accepts the interview slot', body: { status: 'ACCEPTED' } });
    await call('PATCH', `/interviews/${iv1.data.id}/feedback`, { token: T.priya, expect: 200, label: 'Interview feedback recorded',
      body: { rating: 5, techRating: 5, commRating: 4, cultureRating: 5, recommendation: 'PROCEED', feedback: 'Excellent ledger design, clear trade-off reasoning on idempotency. Strong hire.' } });
  }
  await call('PATCH', `/applications/${aApp}/stage`, { token: T.priya, expect: 200, label: 'Aisha → Hiring Manager Round', body: { toStageId: sb['Hiring Manager Round'] } });
  await call('PATCH', `/applications/${aApp}/stage`, { token: T.priya, expect: 200, label: 'Aisha → Offer', body: { toStageId: sb['Offer'] } });
  const off1 = await call('POST', `/applications/${aApp}/offer`, { token: T.priya, expect: 201, label: 'Extend offer to Aisha (₹42L)',
    body: { compensation: 4200000, currency: 'INR', joiningDate: days(60), expiresAt: days(7) } });
  await call('PATCH', `/offers/${off1.data?.id}/respond`, { token: T.rohan, expect: [403, 404], label: "Another candidate cannot answer Aisha's offer", body: { accept: true } });
  await call('PATCH', `/offers/${off1.data?.id}/respond`, { token: T.aisha, expect: 200, label: 'Aisha accepts → HIRED', body: { accept: true } });
  const aAfter = await call('GET', `/applications/${aApp}`, { token: T.aisha, expect: 200, label: 'Aisha reads her application' });
  record('Application status is HIRED', aAfter.data?.status === 'HIRED', `status=${aAfter.data?.status}`);

  // Kabir on senior role: rejected with reason
  await call('PATCH', `/applications/${A['kabir:seniorBackend']}/reject`, { token: T.priya, expect: 200, label: 'Reject Kabir (experience mismatch)', body: { reason: 'EXPERIENCE_MISMATCH', note: 'Role needs 5+ years; encouraged to apply for junior roles.' } });
  await call('PATCH', `/applications/${A['kabir:seniorBackend']}/stage`, { token: T.priya, expect: [400, 409], label: 'Rejected application cannot be moved', body: { toStageId: sb['Online Assessment'] } });

  // Rohan on frontend: interview done, offer pending (shows in his dashboard triage)
  const fe = J.frontend.stages;
  await call('PATCH', `/applications/${A['rohan:frontend']}/stage`, { token: T.priya, expect: 200, label: 'Rohan → Technical Interview', body: { toStageId: fe['Technical Interview'] } });
  const iv2 = await call('POST', `/applications/${A['rohan:frontend']}/interviews`, { token: T.priya, expect: 201, label: 'Schedule Rohan interview (phone)',
    body: { hiringStageId: fe['Technical Interview'], interviewerId: U.priya, scheduledAt: days(-2), durationMinutes: 45, mode: 'PHONE', agendaNotes: 'Component architecture and performance profiling.' } });
  if (iv2.data?.id) await call('PATCH', `/interviews/${iv2.data.id}/feedback`, { token: T.priya, expect: 200, label: 'Rohan interview feedback',
    body: { rating: 4, techRating: 4, commRating: 5, cultureRating: 4, recommendation: 'PROCEED', feedback: 'Very strong on React performance; good communicator.' } });
  await call('PATCH', `/applications/${A['rohan:frontend']}/stage`, { token: T.priya, expect: 200, label: 'Rohan → Offer', body: { toStageId: fe['Offer'] } });
  await call('POST', `/applications/${A['rohan:frontend']}/offer`, { token: T.priya, expect: 201, label: 'Extend offer to Rohan (₹21L), awaiting response',
    body: { compensation: 2100000, currency: 'INR', joiningDate: days(35), expiresAt: days(6) } });

  // Kabir withdraws from frontend
  await call('PATCH', `/applications/${A['kabir:frontend']}/withdraw`, { token: T.kabir, expect: 200, label: 'Kabir withdraws frontend application' });
  await call('PATCH', `/applications/${A['kabir:frontend']}/withdraw`, { token: T.kabir, expect: [400, 409], label: 'Cannot withdraw twice' });

  // Vikram: upcoming onsite interview, then rescheduled
  const dv = J.devops.stages;
  await call('PATCH', `/applications/${A['vikram:devops']}/stage`, { token: T.arjun, expect: 200, label: 'Vikram → Technical Interview', body: { toStageId: dv['Technical Interview'] } });
  const iv3 = await call('POST', `/applications/${A['vikram:devops']}/interviews`, { token: T.arjun, expect: 201, label: 'Schedule Vikram onsite interview',
    body: { hiringStageId: dv['Technical Interview'], interviewerId: U.arjun, scheduledAt: days(3), durationMinutes: 90, mode: 'ONSITE', location: 'Kirana Cloud, 4th floor, Panchshil Tech Park, Yerwada, Pune', agendaNotes: 'Whiteboard: design a blue/green rollout for the POS API. Meet the platform team.' } });
  if (iv3.data?.id) {
    await call('PATCH', `/interviews/${iv3.data.id}/reschedule`, { token: T.arjun, expect: 200, label: 'Reschedule Vikram interview', body: { scheduledAt: days(4), rescheduleReason: 'Panel member travelling; moved one day later.' } });
    await call('PATCH', `/interviews/${iv3.data.id}/candidate-respond`, { token: T.vikram, expect: 200, label: 'Vikram confirms the new slot', body: { status: 'ACCEPTED' } });
  }

  // Meera: in screening; Kabir analyst: screening (bulk move later)
  await call('PATCH', '/applications/bulk-stage', { token: T.arjun, expect: 200, label: 'Bulk-move two analyst applicants to Technical Interview',
    body: { applicationIds: [A['meera:analyst'], A['kabir:analyst']], toStageId: J.analyst.stages['Technical Interview'] } });

  // Invitations
  await call('POST', `/jobs/${frontend}/invitations`, { token: T.priya, expect: [400, 409], label: 'Cannot invite a candidate who already applied', body: { candidateId: P.rohan } });
  await call('POST', `/jobs/${devops}/invitations`, { token: T.priya, expect: [403, 404], label: "Cannot invite to another company's job", body: { candidateId: P.meera } });
  await call('POST', `/jobs/${devops}/invitations`, { token: T.arjun, expect: 201, label: 'Arjun invites Aisha to apply for DevOps (pending invitation)',
    body: { candidateId: P.aisha, message: 'Hi Aisha — your infra work at Razorleaf caught our eye. Would you consider our platform role?', expiresAt: days(5) } });
  const inv3 = await call('POST', `/jobs/${seniorBackend}/invitations`, { token: T.priya, expect: 201, label: 'Priya invites Vikram to Senior Backend',
    body: { candidateId: P.vikram, message: 'Your platform background would be valuable on our payments pod.', expiresAt: days(7) } });
  if (inv3.data?.id) await call('PATCH', `/invitations/${inv3.data.id}/respond`, { token: T.vikram, expect: 200, label: 'Vikram declines the invitation', body: { accept: false } });

  await call('GET', '/applications', { token: T.kabir, expect: 200, label: "Kabir lists his applications" });
  await call('GET', `/applications/${aApp}`, { token: T.kabir, expect: [403, 404], label: "Kabir cannot read Aisha's application" });
  await call('GET', `/jobs/${seniorBackend}/candidates`, { token: T.priya, expect: 200, label: 'AI-ranked candidates for Senior Backend' });
  await call('GET', '/interviews/recruiter/all', { token: T.arjun, expect: 200, label: "Arjun's interview desk" });
  await call('GET', '/offers', { token: T.rohan, expect: 200, label: 'Rohan sees his pending offer' });
  await call('GET', '/invitations', { token: T.aisha, expect: 200, label: 'Aisha sees her invitation' });

  // ── 5. FREELANCE ───────────────────────────────────────────────────────
  heading('5. Freelance — proposals, contracts, escrow, revisions, disputes, reviews');
  const prop = async (who, jobKey, body, label) => (await call('POST', `/jobs/${J[jobKey].id}/proposals`, { token: T[who], expect: 201, label, body: { currency: 'INR', ...body } })).data?.id;

  await call('POST', `/jobs/${landing}/proposals`, { token: T.sana, expect: [400, 422], label: 'Proposal whose milestones do not sum to the bid is rejected',
    body: { bidAmount: 70000, coverLetter: 'x'.repeat(120), milestones: [{ title: 'Everything', amount: 50000, sequence: 1 }] } });
  await call('POST', `/jobs/${landing}/proposals`, { token: T.sana, expect: [400, 422], label: 'Cover letter under 100 chars is rejected',
    body: { bidAmount: 70000, coverLetter: 'I can do it.', milestones: [{ title: 'Everything', amount: 70000, sequence: 1 }] } });
  await call('POST', `/jobs/${landing}/proposals`, { token: T.priya, expect: 403, label: 'Recruiter cannot submit a proposal',
    body: { bidAmount: 70000, coverLetter: 'x'.repeat(120), milestones: [{ title: 'Everything', amount: 70000, sequence: 1 }] } });

  const sanaLanding = await prop('sana', 'landing', {
    bidAmount: 70000, durationDays: 21,
    coverLetter: 'Hi Neha — I have designed launch pages for three Ayurvedic and clean-beauty brands (links in my portfolio), including one that went live on Nykaa. I would start from the brand guidelines, share wireframes within five days, and build in Webflow with a CMS collection for testimonials so the client can update them without us.',
    milestones: [
      { title: 'Wireframes (desktop + mobile)', description: 'Low-fi wireframes and section-by-section copy placement', amount: 15000, sequence: 1 },
      { title: 'High-fidelity designs', description: 'Final Figma designs with component library', amount: 30000, sequence: 2 },
      { title: 'Webflow build & handover', description: 'Responsive build, CMS, 30-min handover call', amount: 25000, sequence: 3 },
    ] }, 'Sana proposes on the landing page (3 milestones, ₹70k)');
  const rohanLanding = await prop('rohan', 'landing', {
    bidAmount: 60000, durationDays: 18,
    coverLetter: 'I am primarily a frontend engineer but I have shipped a few Webflow sites with designers. I can take your Figma and build a fast, responsive page in Webflow with a testimonials CMS, and I am comfortable with tight deadlines.',
    milestones: [{ title: 'Design', amount: 25000, sequence: 1 }, { title: 'Webflow build', amount: 35000, sequence: 2 }] }, 'Rohan proposes on the landing page');
  await call('GET', `/proposals?jobId=${landing}`, { token: T.neha, expect: 200, label: 'Neha reviews proposals' });
  await call('PATCH', `/proposals/${sanaLanding}/shortlist`, { token: T.neha, expect: 200, label: 'Neha shortlists Sana' });
  await call('PATCH', `/proposals/${rohanLanding}/reject`, { token: T.neha, expect: 200, label: 'Neha declines Rohan (chose another)', body: { reason: 'CHOSE_ANOTHER', note: 'Went with a designer-builder; thanks for the thoughtful proposal.' } });
  const c1 = await call('POST', `/proposals/${sanaLanding}/accept`, { token: T.neha, expect: 201, label: 'Neha accepts Sana → contract created', body: {} });
  const C1 = c1.data?.id; const M1 = (c1.data?.milestones || []).sort((a, b) => a.sequence - b.sequence).map((m) => m.id);
  await call('POST', `/proposals/${sanaLanding}/accept`, { token: T.neha, expect: [400, 409], label: 'Accepting the same proposal twice is rejected', body: {} });

  await call('POST', `/milestones/${M1[0]}/submit`, { token: T.sana, expect: [400, 409], label: 'Cannot submit work on an unfunded milestone', body: { note: 'early' } });
  await call('POST', `/milestones/${M1[0]}/fund`, { token: T.rohan, expect: 403, label: 'Freelancer cannot fund milestones', body: {} });
  await call('POST', `/milestones/${M1[0]}/fund`, { token: T.neha, expect: 200, label: 'Fund milestone 1 (escrow)', body: {} });
  const c1a = await call('GET', `/contracts/${C1}`, { token: T.sana, expect: 200, label: 'Sana views the contract' });
  record('Contract becomes ACTIVE after first funding', c1a.data?.status === 'ACTIVE', `status=${c1a.data?.status}`);
  await call('GET', `/contracts/${C1}`, { token: T.rohan, expect: [403, 404], label: "Rohan cannot view Sana's contract" });
  await call('POST', `/milestones/${M1[0]}/submit`, { token: T.sana, expect: 200, label: 'Sana submits wireframes',
    body: { note: 'Wireframes for all 7 sections, desktop and mobile. I moved social proof above the ingredients block — rationale in the Figma comments.', attachmentUrls: ['https://www.figma.com/file/demo-wireframes'] } });
  const walletBefore = Number((await call('GET', '/wallet', { token: T.sana })).data?.availableBalance || 0);
  await call('POST', `/milestones/${M1[0]}/approve`, { token: T.neha, expect: 200, label: 'Neha approves milestone 1 → payment released' });
  await call('POST', `/milestones/${M1[0]}/approve`, { token: T.neha, expect: 409, label: 'Approving a PAID milestone again is rejected' });
  const walletAfter = Number((await call('GET', '/wallet', { token: T.sana })).data?.availableBalance || 0);
  record('Sana wallet credited ₹13,500 (₹15,000 − 10% platform fee)', Math.abs(walletAfter - walletBefore - 13500) < 0.01, `delta=${walletAfter - walletBefore}`);

  await call('POST', `/milestones/${M1[1]}/fund`, { token: T.neha, expect: 200, label: 'Fund milestone 2', body: {} });
  await call('POST', `/milestones/${M1[1]}/submit`, { token: T.sana, expect: 200, label: 'Sana submits hi-fi designs', body: { note: 'Final designs, plus a component page for the Webflow build.', attachmentUrls: ['https://www.figma.com/file/demo-hifi'] } });
  await call('POST', `/milestones/${M1[1]}/request-revision`, { token: T.neha, expect: [400, 422], label: 'Revision feedback must be descriptive', body: { feedback: 'fix' } });
  await call('POST', `/milestones/${M1[1]}/request-revision`, { token: T.neha, expect: 200, label: 'Neha requests a revision',
    body: { feedback: 'Client wants the hero to lead with the Kumkumadi serum instead of the full range, and the CTA in their saffron brand colour. Everything else approved.' } });
  // M1[2] stays PENDING → contract shows 1 paid / 1 revision / 1 pending

  // Deck: Sana, single milestone → completed + double-blind reviews
  const sanaDeck = await prop('sana', 'deck', { bidAmount: 28000, durationDays: 5,
    coverLetter: 'I design a handful of seed and Series A decks every quarter, including two for climate-tech founders. I will build a simple visual system first, then the 14 slides and a one-page teaser, all in Figma with a PDF export.',
    milestones: [{ title: 'Full deck + teaser', amount: 28000, sequence: 1 }] }, 'Sana proposes on the pitch deck');
  const c2 = await call('POST', `/proposals/${sanaDeck}/accept`, { token: T.neha, expect: 201, label: 'Neha accepts deck proposal', body: {} });
  const C2 = c2.data?.id; const M2 = c2.data?.milestones?.[0]?.id;
  await call('POST', `/milestones/${M2}/fund`, { token: T.neha, expect: 200, label: 'Fund deck milestone', body: {} });
  await call('POST', `/milestones/${M2}/submit`, { token: T.sana, expect: 200, label: 'Sana delivers the deck', body: { note: 'Deck and teaser attached (Figma + PDF).', attachmentUrls: ['https://www.figma.com/file/demo-deck'] } });
  await call('POST', `/milestones/${M2}/approve`, { token: T.neha, expect: 200, label: 'Neha approves deck' });
  const c2b = await call('GET', `/contracts/${C2}`, { token: T.neha });
  record('Single-milestone contract auto-COMPLETES', c2b.data?.status === 'COMPLETED', `status=${c2b.data?.status}`);
  await call('POST', `/contracts/${C2}/reviews`, { token: T.sana, expect: 201, label: 'Sana reviews Neha', body: { rating: 5, commRating: 5, qualityRating: 5, comment: 'Clear brief, fast feedback, paid on time. Would work with Pixelloom again.' } });
  await call('POST', `/contracts/${C2}/reviews`, { token: T.neha, expect: 201, label: 'Neha reviews Sana', body: { rating: 5, commRating: 5, qualityRating: 5, comment: 'Beautiful work, delivered a day early. The founder closed their round with this deck.' } });
  await call('POST', `/contracts/${C2}/reviews`, { token: T.neha, expect: [400, 409], label: 'Cannot review the same contract twice', body: { rating: 1 } });
  await call('POST', `/contracts/${C1}/reviews`, { token: T.neha, expect: [400, 409], label: 'Cannot review a contract that is still active', body: { rating: 5 } });

  // RN sprint: Rohan, two milestones → first paid, second disputed → admin split
  const rohanRN = await prop('rohan', 'rnSprint', { bidAmount: 110000, durationDays: 14, estimatedHours: 70,
    coverLetter: 'I have fixed exactly this class of problem before: my Kisan Mandi app renders 8,000-row price lists on 2GB devices using FlashList and memoised rows. For offline sync I would move bills into a WatermelonDB queue with idempotent replay and add tests for flaky-network cases.',
    milestones: [{ title: 'Crash-free product list', description: 'FlashList migration, memory profiling on 2GB device', amount: 50000, sequence: 1 },
      { title: 'Reliable offline bill sync', description: 'Queued idempotent sync + integration tests', amount: 60000, sequence: 2 }] }, 'Rohan proposes on the RN sprint');
  const kabirRN = await prop('kabir', 'rnSprint', { bidAmount: 40000, durationDays: 20,
    coverLetter: 'I have built React apps and would like to take on this React Native project. I can learn the codebase quickly and will communicate daily about progress and blockers.',
    milestones: [{ title: 'All fixes', amount: 40000, sequence: 1 }] }, 'Kabir proposes on the RN sprint');
  await call('PATCH', `/proposals/${kabirRN}/withdraw`, { token: T.kabir, expect: 200, label: 'Kabir withdraws his proposal' });
  const c3 = await call('POST', `/proposals/${rohanRN}/accept`, { token: T.arjun, expect: 201, label: 'Arjun accepts Rohan → contract', body: {} });
  const C3 = c3.data?.id; const M3 = (c3.data?.milestones || []).sort((a, b) => a.sequence - b.sequence).map((m) => m.id);
  await call('POST', `/milestones/${M3[0]}/fund`, { token: T.arjun, expect: 200, label: 'Fund RN milestone 1', body: {} });
  await call('POST', `/milestones/${M3[0]}/submit`, { token: T.rohan, expect: 200, label: 'Rohan submits crash fix', body: { note: 'Product list now stable at 12k SKUs on a Redmi 9A (2GB). Memory profile attached.', attachmentUrls: ['https://github.com/kiranacloud/pos-app/pull/482'] } });
  await call('POST', `/milestones/${M3[0]}/approve`, { token: T.arjun, expect: 200, label: 'Arjun approves RN milestone 1' });
  await call('POST', `/milestones/${M3[1]}/fund`, { token: T.arjun, expect: 200, label: 'Fund RN milestone 2', body: {} });
  await call('POST', `/milestones/${M3[1]}/submit`, { token: T.rohan, expect: 200, label: 'Rohan submits offline sync', body: { note: 'Sync queue with idempotent replay and 14 integration tests.', attachmentUrls: ['https://github.com/kiranacloud/pos-app/pull/497'] } });
  await call('POST', `/milestones/${M3[1]}/dispute`, { token: T.arjun, expect: [400, 422], label: 'Dispute reason must be at least 20 characters', body: { reason: 'not done' } });
  const disp = await call('POST', `/milestones/${M3[1]}/dispute`, { token: T.arjun, expect: [200, 201], label: 'Arjun raises a dispute on milestone 2',
    body: { reason: 'Sync still drops bills when the app is killed mid-upload; 3 of 40 test stores lost bills on Monday. We need this fixed before paying in full.' } });

  // Meera on Power BI (hourly): shortlisted, still open
  const meeraPBI = await prop('meera', 'metabase', { bidAmount: 48000, estimatedHours: 30, durationDays: 12,
    coverLetter: 'I built Delhivery’s hub-capacity dashboard in Power BI on top of PostgreSQL views, so the ageing-bucket and agent-performance pages map closely to work I have done. I would start with the SQL views so your data team can own them after handover.',
    milestones: [{ title: 'SQL views + data model', amount: 18000, sequence: 1 }, { title: 'Report pages + handover', amount: 30000, sequence: 2 }] }, 'Meera proposes on the Power BI dashboard');
  await call('PATCH', `/proposals/${meeraPBI}/shortlist`, { token: T.priya, expect: 200, label: 'Priya shortlists Meera' });

  // ── 6. PAYMENTS ────────────────────────────────────────────────────────
  heading('6. Wallet & payouts');
  await call('GET', '/wallet/transactions', { token: T.sana, expect: 200, label: 'Sana wallet transactions' });
  await call('POST', '/payouts', { token: T.sana, expect: [400, 422], label: 'Payout below the ₹500 minimum is rejected', body: { amount: 100, payoutMethod: 'UPI', payoutDetails: { upiId: 'sana.sheikh@okicici' } } });
  await call('POST', '/payouts', { token: T.sana, expect: [400, 409, 422], label: 'Payout above balance is rejected', body: { amount: 10000000, payoutMethod: 'UPI', payoutDetails: { upiId: 'sana.sheikh@okicici' } } });
  await call('POST', '/payouts', { token: T.sana, expect: 201, label: 'Sana withdraws ₹20,000 to UPI', body: { amount: 20000, payoutMethod: 'UPI', payoutDetails: { upiId: 'sana.sheikh@okicici' } } });
  await call('POST', '/payouts', { token: T.rohan, expect: 201, label: 'Rohan withdraws ₹30,000 by bank transfer',
    body: { amount: 30000, payoutMethod: 'BANK_TRANSFER', payoutDetails: { accountHolder: 'Rohan Iyer', accountNumber: 'XXXXXXXX4417', ifsc: 'HDFC0001234' } } });
  const mf = await call('POST', '/payouts', { token: T.rohan, body: { amount: 1000, payoutMethod: 'UPI', payoutDetails: { upiId: 'rohan@oksbi' }, mockFail: true } });
  record('SECURITY: client-controlled "mockFail" flag should not be accepted by the real payout API', mf.status >= 400,
    `accepted with status ${mf.status} → payout ${mf.data?.status}; the flag leaks test hooks into production`);
  if (mf.data?.id) await call('POST', `/payouts/${mf.data.id}/retry`, { token: T.rohan, expect: 200, label: 'Retry the failed payout' });
  await call('GET', '/payouts', { token: T.rohan, expect: 200, label: 'Rohan payout history' });

  // ── 7. MESSAGING ───────────────────────────────────────────────────────
  heading('7. Chat & notifications');
  const chats = [
    ['neha', C1, ['Hi Sana! Kicking off today — the brand guideline PDF is in the contract files. Any questions before wireframes?', 'Shared the hi-fi files. One revision note from the client on the hero; details in the milestone.']],
    ['sana', C1, ['Thanks Neha! All clear. Wireframes will be in by Thursday.', 'Got it — swapping the hero to Kumkumadi and the saffron CTA, will resubmit by tomorrow.']],
    ['arjun', C3, ['Rohan, flagging a dispute on the sync milestone — three stores lost bills on Monday. Can we get on a call?']],
    ['rohan', C3, ['Understood. I think it is the app being killed during upload before the queue commits. I can reproduce and will share a fix plan today.']],
  ];
  for (const [who, contractId, msgs] of chats) {
    const rooms = await call('GET', '/chat/rooms', { token: T[who] });
    const list = Array.isArray(rooms.data) ? rooms.data : rooms.data?.data || [];
    const room = list.find((r) => r.contractId === contractId || r.contract?.id === contractId) || list[0];
    if (!record(`${who}: contract chat room exists`, !!room, JSON.stringify(rooms.data)?.slice(0, 200))) continue;
    for (const body of msgs) await call('POST', `/chat/rooms/${room.id}/messages`, { token: T[who], expect: 201, label: `${who} sends a message`, body: { body } });
    await call('PATCH', `/chat/rooms/${room.id}/read`, { token: T[who], expect: 200, label: `${who} marks room read` });
  }
  {
    const rooms = await call('GET', '/chat/rooms', { token: T.sana });
    const room = (Array.isArray(rooms.data) ? rooms.data : rooms.data?.data || [])[0];
    if (room) await call('GET', `/chat/rooms/${room.id}/messages`, { token: T.kabir, expect: [403, 404], label: "Kabir cannot read Sana's chat" });
    if (room) await call('POST', `/chat/rooms/${room.id}/messages`, { token: T.sana, expect: [400, 422], label: 'Empty message is rejected', body: { body: '' } });
  }
  const n = await call('GET', '/notifications', { token: T.aisha, expect: 200, label: 'Aisha notifications' });
  const nlist = Array.isArray(n.data) ? n.data : n.data?.data || [];
  record('Aisha has notifications for her hiring journey', nlist.length >= 3, `count=${nlist.length}`);
  if (nlist[0]) await call('PATCH', `/notifications/${nlist[0].id}/read`, { token: T.aisha, expect: 200, label: 'Mark one notification read' });

  // ── 8. SUPPORT ─────────────────────────────────────────────────────────
  heading('8. Support tickets');
  const t1 = await call('POST', '/support/tickets', { token: T.rohan, expect: [200, 201], label: 'Rohan opens a payout ticket',
    body: { issueType: 'PAYMENT', subject: 'Payout retry still showing as processing', description: 'My ₹1,000 UPI payout failed yesterday and I hit retry. It has been processing for 20 hours. Can you confirm whether it went through so I do not retry again?' } });
  await call('POST', '/support/tickets', { token: T.meera, expect: [200, 201], label: 'Meera asks about the profile fee',
    body: { issueType: 'ACCOUNT', subject: 'Is the ₹499 full-time fee one-time?', description: 'Before I pay, can you confirm the candidate fee is a one-time charge and covers all future full-time applications?' } });
  await call('GET', '/support/tickets/my', { token: T.rohan, expect: 200, label: 'Rohan sees his tickets' });
  await call('GET', '/admin/support/tickets', { token: T.rohan, expect: 403, label: 'Non-admin cannot list all tickets' });
  const at = await call('GET', '/admin/support/tickets', { token: T.admin, expect: 200, label: 'Admin support queue' });
  const t1id = t1.data?.id || t1.data?.ticket?.id;
  if (t1id) await call('POST', `/admin/support/tickets/${t1id}/reply`, { token: T.admin, expect: 200, label: 'Admin replies to Rohan',
    body: { reply: 'Hi Rohan, the retry succeeded — the ₹1,000 reached your UPI at 10:42 today. The status label lagged behind; we have fixed it on your account. Sorry for the worry!', status: 'RESOLVED' } });
  record('Ticket reply email generated (stubbed)', !!lastMailTo(emailOf('rohan', CANDIDATES.rohan)));

  // ── 9. ADMIN ───────────────────────────────────────────────────────────
  heading('9. Admin — KYC, disputes, users, financials, impersonation');
  const kyc = await call('GET', '/admin/verifications', { token: T.admin, expect: 200, label: 'KYC queue' });
  const kycList = Array.isArray(kyc.data) ? kyc.data : kyc.data?.data || [];
  const kycFor = (name) => kycList.find((k) => JSON.stringify(k).includes(name));
  const kPriya = kycFor('Finlytics') || kycFor('Priya Raman');
  const kNeha = kycFor('Pixelloom') || kycFor('Neha Kapoor');
  record('KYC queue contains the demo submissions', !!kPriya && !!kNeha, `found ${kycList.length} items`);
  if (kPriya) await call('POST', `/admin/verifications/${kPriya.id}/approve`, { token: T.admin, expect: 200, label: 'Approve Finlytics KYC', body: { note: 'COI and GST match MCA records.' } });
  if (kNeha) await call('POST', `/admin/verifications/${kNeha.id}/request-info`, { token: T.admin, expect: 200, label: 'Request more info from Pixelloom',
    body: { message: 'Please upload the GST registration certificate; the COI alone is not enough for business KYC.' } });

  const ds = await call('GET', '/admin/disputes', { token: T.admin, expect: 200, label: 'Dispute queue' });
  const dList = Array.isArray(ds.data) ? ds.data : ds.data?.data || [];
  const D = dList.find((d) => d.milestoneId === M3[1] || d.milestone?.id === M3[1]) || disp.data;
  if (D?.id) {
    await call('GET', `/admin/disputes/${D.id}`, { token: T.admin, expect: 200, label: 'Dispute detail' });
    await call('PATCH', `/admin/disputes/${D.id}/assign`, { token: T.admin, expect: 200, label: 'Assign dispute to self' });
    await call('POST', `/admin/disputes/${D.id}/resolve`, { token: T.admin, expect: [400, 422], label: 'Split that does not equal escrow is rejected',
      body: { amountToFreelancer: 60000, amountToClient: 60000, resolutionNote: 'Invalid split for testing.' } });
    await call('POST', `/admin/disputes/${D.id}/resolve`, { token: T.admin, expect: 200, label: 'Resolve: ₹42k to Rohan, ₹18k refunded',
      body: { amountToFreelancer: 42000, amountToClient: 18000, resolutionNote: 'Sync queue and tests delivered (≈70% of scope). The kill-during-upload edge case is unresolved, so 30% is refunded to the client. Both parties agreed on a call on 12 Dec.' } });
  } else record('Dispute visible in admin queue', false, JSON.stringify(ds.data)?.slice(0, 200));

  const users = await call('GET', '/admin/users?q=demo.bivio.test', { token: T.admin, expect: 200, label: 'User list' });
  await call('GET', `/admin/users/${U.kabir}`, { token: T.admin, expect: 200, label: 'User detail' });
  const fin = await call('GET', '/admin/financials', { token: T.admin, expect: 200, label: 'Platform financials' });
  note(`financials payload keys: ${Object.keys(fin.data || {}).join(', ')}`);
  await call('GET', '/admin/settings', { token: T.admin, expect: 200, label: 'Platform settings' });
  await call('GET', '/admin/dashboard/stats', { token: T.admin, expect: 200, label: 'Admin dashboard stats' });
  await call('GET', '/admin/users', { token: T.priya, expect: 403, label: 'Recruiter cannot access admin' });
  await call('POST', `/admin/users/${U.kabir}/impersonate`, { token: T.admin, expect: [400, 422], label: 'Impersonation needs a reason', body: { reason: 'x' } });
  const imp = await call('POST', `/admin/users/${U.rohan}/impersonate`, { token: T.admin, expect: [200, 201], label: 'Impersonate Rohan (support investigation)', body: { reason: 'Investigating payout status reported in support ticket.' } });
  if (imp.data?.accessToken) {
    await call('GET', '/wallet', { token: imp.data.accessToken, expect: 200, label: 'Impersonator can read the wallet' });
    await call('POST', '/payouts', { token: imp.data.accessToken, expect: 403, label: 'Impersonator cannot move money', body: { amount: 500, payoutMethod: 'UPI', payoutDetails: { upiId: 'x@upi' } } });
  }

  // ── 10. Final state checks ─────────────────────────────────────────────
  heading('10. Final state');
  const rw = Number((await call('GET', '/wallet', { token: T.rohan })).data?.availableBalance || 0);
  note(`Rohan wallet: ₹${rw.toLocaleString('en-IN')} (45k + 37.8k dispute share − 30k − 1k payouts, expected ₹51,800)`);
  record('Rohan wallet = ₹51,800 after milestone, dispute split and payouts', Math.abs(rw - 51800) < 0.01, `got ${rw}`);
  const sw = Number((await call('GET', '/wallet', { token: T.sana })).data?.availableBalance || 0);
  record('Sana wallet = ₹18,700 (13.5k + 25.2k − 20k payout)', Math.abs(sw - 18700) < 0.01, `got ${sw}`);
  const c3f = await call('GET', `/contracts/${C3}`, { token: T.arjun });
  note(`RN contract status after dispute: ${c3f.data?.status}`);

  // ── summary ────────────────────────────────────────────────────────────
  const checks = results.filter((r) => r.ok !== null);
  const failed = checks.filter((r) => !r.ok);
  console.log(`\n${'═'.repeat(60)}\n ${C.g}PASS ${checks.length - failed.length}${C.x}   ${C.r}FAIL ${failed.length}${C.x}`);
  for (const f of failed) console.log(`  ${C.r}✗${C.x} [${f.section}] ${f.label}\n      ${f.detail}`);
  if (process.env.REPORT) fs.writeFileSync(process.env.REPORT, JSON.stringify(results, null, 2));
  console.log(`\nDemo logins (password ${PASSWORD}):`);
  for (const [k, p] of Object.entries(everyone)) console.log(`  ${p.fullName.padEnd(14)} ${emailOf(k, p)}`);
}

main().catch((e) => { console.error(e); process.exit(1); });
