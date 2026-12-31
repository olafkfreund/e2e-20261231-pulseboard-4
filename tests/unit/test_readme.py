# AC#13: README.md explains how to install, start and test the service
# (install steps, start via `python -m pulseboard`, test via `pytest`).
from pathlib import Path

import pytest


def _find_readme():
    here = Path(__file__).resolve()
    for parent in here.parents:
        for candidate in (parent / "README.md", parent / ".worktree" / "README.md"):
            if candidate.is_file():
                return candidate
    return None


@pytest.fixture
def readme_text():
    path = _find_readme()
    assert path is not None, "README.md not found"
    return path.read_text(encoding="utf-8")


def test_readme_exists_and_is_not_empty(readme_text):
    assert readme_text.strip() != ""


def test_readme_documents_install_step(readme_text):
    assert "install" in readme_text.lower()


def test_readme_documents_start_command(readme_text):
    assert "python -m pulseboard" in readme_text


def test_readme_documents_test_command(readme_text):
    assert "pytest" in readme_text
