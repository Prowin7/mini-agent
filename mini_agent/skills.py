"""Skills: short how-to notes in mini_agent/skills/<name>/SKILL.md that the model can load when one fits.

Only the agent's own folder is read, never the target repo: text from the repo must not become instructions.
Each SKILL.md starts with a header:
    ---
    name: <same as the folder name>
    description: <one line>
    ---
"""

import re
from pathlib import Path

from mini_agent.models import Skill

SKILLS_DIR = Path(__file__).resolve().parent / "skills"
SKILL_FILE = "SKILL.md"
NAME_PATTERN = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")


class SkillError(Exception):
    """A skill file is missing or malformed."""


def load_skills(skills_dir=SKILLS_DIR):
    """Read every skill folder. Returns (skills sorted by name, problems with the ones skipped)."""
    skills = []
    problems = []
    if not skills_dir.is_dir():
        return skills, problems
    for skill_dir in sorted(skills_dir.iterdir()):
        if not skill_dir.is_dir():
            continue
        try:
            skills.append(read_skill(skill_dir))
        except SkillError as error:
            problems.append(f"{skill_dir.name}: {error}")
    return skills, problems


def read_skill(skill_dir):
    skill_file = skill_dir / SKILL_FILE
    if not skill_file.is_file():
        raise SkillError(f"no {SKILL_FILE}")
    lines = skill_file.read_text(encoding="utf-8").splitlines()
    if not lines or lines[0].strip() != "---":
        raise SkillError("header must start with a '---' line")

    header_end = None
    for index in range(1, len(lines)):
        if lines[index].strip() == "---":
            header_end = index
            break
    if header_end is None:
        raise SkillError("header has no closing '---' line")

    header = {}
    for line in lines[1:header_end]:
        key, separator, value = line.partition(":")
        if separator:
            header[key.strip()] = value.strip()

    name = header.get("name", "")
    description = header.get("description", "")
    if name != skill_dir.name:
        raise SkillError(f"name '{name}' must match the folder name")
    if not NAME_PATTERN.fullmatch(name):
        raise SkillError("name must be lowercase letters, digits and dashes")
    if not description:
        raise SkillError("description is missing")
    body = "\n".join(lines[header_end + 1:]).strip()
    if not body:
        raise SkillError("body is empty")
    return Skill(name=name, description=description, body=body)


def format_skill_list(skills):
    """Text listing the skills for the model, or "" when there are none."""
    if not skills:
        return ""
    lines = ["Skills (short how-to notes): call load_skill with a name when one fits the task."]
    for skill in skills:
        lines.append(f"- {skill.name}: {skill.description}")
    return "\n".join(lines)
