"""Find catalogue skills in résumé text.

The catalogue is the platform's `skills` table, so every suggestion maps to a
real skill id the profile can store. ALIASES cover common spellings. Terms that
are also ordinary English words ("Go", "Express") are WEAK: they only count when
they appear in the skills section, never in prose.

Longer names are matched first and their text is blanked out, so "React Native"
does not also produce "React", and "Node.js" inside "Node.js/Express" is one hit.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

# alias (lowercase) -> catalogue name
ALIASES: dict[str, str] = {
    "reactjs": "React", "react.js": "React", "react js": "React",
    "nodejs": "Node.js", "node js": "Node.js", "node": "Node.js",
    "postgres": "PostgreSQL", "postgre sql": "PostgreSQL", "psql": "PostgreSQL",
    "k8s": "Kubernetes", "golang": "Go",
    "nextjs": "Next.js", "next js": "Next.js",
    "vuejs": "Vue.js", "vue": "Vue.js", "vue js": "Vue.js",
    "expressjs": "Express.js", "express js": "Express.js", "express": "Express.js",
    "typescript": "TypeScript", "ts": "TypeScript",
    "amazon web services": "AWS",
    "ci cd": "CI/CD", "cicd": "CI/CD", "ci/cd pipelines": "CI/CD",
    "continuous integration": "CI/CD",
    "powerbi": "Power BI", "microsoft power bi": "Power BI",
    "tailwind": "Tailwind CSS", "tailwindcss": "Tailwind CSS",
    "springboot": "Spring Boot", "spring-boot": "Spring Boot",
    "mongo": "MongoDB", "mongo db": "MongoDB",
    "ml": "Machine Learning", "machine-learning": "Machine Learning",
    "ui/ux": "UI/UX Design", "ux/ui": "UI/UX Design", "ui ux": "UI/UX Design",
    "ux design": "UI/UX Design", "ui design": "UI/UX Design", "user experience design": "UI/UX Design",
    "illustrator": "Adobe Illustrator",
    "react-native": "React Native",
    "graph ql": "GraphQL", "apache kafka": "Kafka", "redis cache": "Redis",
    "github actions": "CI/CD", "jenkins": "CI/CD",
}
# Matched only inside a skills section (they are everyday words / too short).
WEAK = {"go", "express", "node", "vue", "ts", "ml", "tools"}

SECTION_CONFIDENCE = {"skills": 0.95, "experience": 0.8, "projects": 0.8, "certifications": 0.75}


@dataclass
class SkillHit:
    skill_id: str
    name: str
    matched_as: set[str] = field(default_factory=set)
    sections: set[str] = field(default_factory=set)
    count: int = 0

    @property
    def confidence(self) -> float:
        return max((SECTION_CONFIDENCE.get(s, 0.6) for s in self.sections), default=0.6)

    def to_dict(self) -> dict:
        return {
            "skillId": self.skill_id, "name": self.name, "matchedAs": sorted(self.matched_as),
            "sections": sorted(self.sections), "count": self.count,
            "confidence": round(self.confidence, 2),
        }


def _pattern(term: str) -> re.Pattern:
    return re.compile(rf"(?<![\w+#.]){re.escape(term)}(?![\w+#]|\.\w)", re.I)


class SkillMatcher:
    def __init__(self, catalogue: list[tuple[str, str]]) -> None:
        """catalogue: (skill_id, name) of approved skills."""
        by_name = {name.lower(): (sid, name) for sid, name in catalogue}
        terms: list[tuple[str, str, str]] = []   # (term, skill_id, canonical name)
        for sid, name in catalogue:
            terms.append((name, sid, name))
        for alias, canonical in ALIASES.items():
            hit = by_name.get(canonical.lower())
            if hit:
                terms.append((alias, hit[0], hit[1]))
        # longest first, so "React Native" claims its text before "React"
        terms.sort(key=lambda t: -len(t[0]))
        self._terms = [(t, sid, name, _pattern(t), t.lower() in WEAK) for t, sid, name in terms]

    def find(self, sections: list[tuple[str, str]]) -> dict[str, SkillHit]:
        """sections: (section key, text). Returns hits keyed by skill id."""
        hits: dict[str, SkillHit] = {}
        for key, text in sections:
            remaining = text
            for term, sid, name, pattern, weak in self._terms:
                if weak and key != "skills":
                    continue
                found = list(pattern.finditer(remaining))
                if not found:
                    continue
                hit = hits.setdefault(sid, SkillHit(sid, name))
                hit.matched_as.add(term if term != name else name)
                hit.sections.add(key)
                hit.count += len(found)
                remaining = pattern.sub(lambda m: " " * len(m.group(0)), remaining)
        return hits


_SPLIT = re.compile(r"\s*(?:,|\||•|·|;|\n|\t| - | – )\s*")


def unmatched_skill_phrases(skills_text: str, matched_names: set[str], limit: int = 30) -> list[str]:
    """Items listed in the skills section that are not in the catalogue
    (shown to the candidate for information; they cannot be stored as skills)."""
    lowered = {n.lower() for n in matched_names} | set(ALIASES)
    out: list[str] = []
    for raw in _SPLIT.split(skills_text):
        item = re.sub(r"^[A-Za-z &/]{2,30}:\s*", "", raw).strip(" .:()[]")
        item = re.sub(r"\s+", " ", item)
        if not item or len(item) > 40 or len(item.split()) > 4 or not re.search(r"[A-Za-z]", item):
            continue
        if item.lower() in lowered or any(_pattern(n).search(item) for n in matched_names):
            continue
        if item not in out:
            out.append(item)
        if len(out) >= limit:
            break
    return out
