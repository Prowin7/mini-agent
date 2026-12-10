from mini_agent.models import Skill
from mini_agent.knowledge.skills import format_skill_list, load_skills


def write_skill(skills_dir, folder, text):
    skill_dir = skills_dir / folder
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(text)


def test_reads_header_and_body(tmp_path):
    write_skill(tmp_path, "fix-it", "---\nname: fix-it\ndescription: How to fix it.\n---\n\nStep one.\nStep two.\n")
    skills, problems = load_skills(tmp_path)
    assert problems == []
    assert skills == [Skill(name="fix-it", description="How to fix it.", body="Step one.\nStep two.")]


def test_skills_are_sorted_and_loose_files_ignored(tmp_path):
    write_skill(tmp_path, "zeta", "---\nname: zeta\ndescription: z\n---\nbody\n")
    write_skill(tmp_path, "alpha", "---\nname: alpha\ndescription: a\n---\nbody\n")
    (tmp_path / "notes.txt").write_text("not a skill")
    skills, problems = load_skills(tmp_path)
    names = []
    for skill in skills:
        names.append(skill.name)
    assert names == ["alpha", "zeta"]
    assert problems == []


def test_bad_skills_are_skipped_with_a_reason(tmp_path):
    write_skill(tmp_path, "no-header", "just text\n")
    write_skill(tmp_path, "unclosed", "---\nname: unclosed\ndescription: d\nbody\n")
    write_skill(tmp_path, "wrong-name", "---\nname: other\ndescription: d\n---\nbody\n")
    write_skill(tmp_path, "no-description", "---\nname: no-description\n---\nbody\n")
    write_skill(tmp_path, "empty-body", "---\nname: empty-body\ndescription: d\n---\n\n")
    write_skill(tmp_path, "Bad_Name", "---\nname: Bad_Name\ndescription: d\n---\nbody\n")
    (tmp_path / "no-file").mkdir()

    skills, problems = load_skills(tmp_path)

    assert skills == []
    assert len(problems) == 7
    joined = "\n".join(problems)
    assert "no-header: header must start" in joined
    assert "unclosed: header has no closing" in joined
    assert "wrong-name: name 'other' must match" in joined
    assert "no-description: description is missing" in joined
    assert "empty-body: body is empty" in joined
    assert "Bad_Name: name must be lowercase" in joined
    assert "no-file: no SKILL.md" in joined


def test_missing_folder_gives_no_skills(tmp_path):
    assert load_skills(tmp_path / "nothing") == ([], [])


def test_bundled_skills_all_load():
    skills, problems = load_skills()
    assert problems == []
    names = []
    for skill in skills:
        names.append(skill.name)
    assert names == ["fix-failing-pytest", "minimal-diff"]


def test_skill_list_shows_names_and_descriptions():
    skills = [Skill(name="a", description="Does A.", body="x"), Skill(name="b", description="Does B.", body="y")]
    text = format_skill_list(skills)
    assert "load_skill" in text
    assert "- a: Does A." in text
    assert "- b: Does B." in text
    assert format_skill_list([]) == ""
