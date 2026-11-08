"""Repository files that tools parse: a syntax error here silently disables them
(a broken workflow file means CI runs no tests at all)."""

from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
YAML_FILES = sorted(
    p for pattern in ("*.yml", "*.yaml", ".github/workflows/*.yml") for p in REPO.glob(pattern)
)


def test_yaml_files_found():
    names = {p.name for p in YAML_FILES}
    assert {"ci.yml", "docker-compose.yml", "providers.yaml"} <= names


@pytest.mark.parametrize("path", YAML_FILES, ids=lambda p: str(p.relative_to(REPO)))
def test_yaml_parses(path):
    assert yaml.safe_load(path.read_text()) is not None


def test_ci_workflow_has_its_jobs():
    workflow = yaml.safe_load((REPO / ".github/workflows/ci.yml").read_text())
    assert workflow["name"] == "CI"
    assert {"test", "stack", "infra"} <= set(workflow["jobs"])
