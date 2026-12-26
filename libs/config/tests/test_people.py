"""The people directory: the public file merged with the untracked local one (real people stay out of git)."""

from pathlib import Path

from miva_config.people import load_people

PUBLIC = """meeting_domain: example.com
people:
  - { email: asha@example.com, display_name: Asha Rao, role: shift_lead }
  - { email: tom@example.com, display_name: Tom Okafor, role: operator }
"""


def test_local_entries_are_added_and_replace_the_same_email(tmp_path: Path):
    (tmp_path / "people.yaml").write_text(PUBLIC)
    (tmp_path / "people.local.yaml").write_text(
        "people:\n"
        "  - { email: tester@example.org, display_name: Tester, role: shift_lead }\n"
        "  - { email: TOM@example.com, display_name: Tom O, role: playout_sre }\n"
    )
    data = load_people(tmp_path / "people.yaml")
    by = {p["email"].lower(): p for p in data["people"]}
    assert set(by) == {"asha@example.com", "tom@example.com", "tester@example.org"}
    assert by["tom@example.com"]["role"] == "playout_sre" and data["meeting_domain"] == "example.com"


def test_without_a_local_file_the_public_one_is_used(tmp_path: Path):
    (tmp_path / "people.yaml").write_text(PUBLIC)
    assert [p["email"] for p in load_people(tmp_path / "people.yaml")["people"]] == [
        "asha@example.com",
        "tom@example.com",
    ]


def test_the_local_file_is_kept_out_of_git():
    root = Path(__file__).resolve().parents[3]
    assert "policies/people.local.yaml" in (root / ".gitignore").read_text().splitlines()


def test_evals_and_tests_can_skip_the_local_file(tmp_path):
    (tmp_path / "people.yaml").write_text("people:\n  - {email: a@example.com, role: operator}\n")
    (tmp_path / "people.local.yaml").write_text("people:\n  - {email: me@real.test, role: shift_lead}\n")
    assert [p["email"] for p in load_people(tmp_path / "people.yaml", include_local=False)["people"]] == [
        "a@example.com"
    ]


def test_the_local_file_can_live_elsewhere(tmp_path: Path):
    """GKE: the real-people file is a mounted secret, not a sibling of people.yaml."""
    (tmp_path / "people.yaml").write_text("people:\n  - { email: a@example.com, role: operator }\n")
    secret = tmp_path / "secrets" / "PEOPLE_LOCAL_YAML"
    secret.parent.mkdir()
    secret.write_text("people:\n  - { email: b@example.org, role: shift_lead }\n")
    data = load_people(tmp_path / "people.yaml", local_path=secret)
    assert [p["email"] for p in data["people"]] == ["a@example.com", "b@example.org"]
