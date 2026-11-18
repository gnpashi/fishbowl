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


class _ComposeLoader(yaml.SafeLoader):
    """Docker Compose's own tags (!reset, !override: replace a list when merging files)."""


for _tag in ("!reset", "!override"):
    _ComposeLoader.add_constructor(
        _tag,
        lambda loader, node: (
            loader.construct_sequence(node)
            if isinstance(node, yaml.SequenceNode)
            else loader.construct_mapping(node)
            if isinstance(node, yaml.MappingNode)
            else loader.construct_scalar(node)
        ),
    )


@pytest.mark.parametrize("path", YAML_FILES, ids=lambda p: str(p.relative_to(REPO)))
def test_yaml_parses(path):
    loader = _ComposeLoader if path.name.startswith("docker-compose") else yaml.SafeLoader
    assert yaml.load(path.read_text(), Loader=loader) is not None  # noqa: S506 - safe loader


def test_ci_workflow_has_its_jobs():
    workflow = yaml.safe_load((REPO / ".github/workflows/ci.yml").read_text())
    assert workflow["name"] == "CI"
    assert {"test", "stack", "infra"} <= set(workflow["jobs"])
