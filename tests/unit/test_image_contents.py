"""What the lab image must hold that lives outside lab/ (the second real worker run
failed because infra/worker-init.sh was not in the image; the first fix then missed
that .dockerignore excluded infra/)."""

import fnmatch
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


def _ignored(path: str) -> bool:
    """Docker's rule: the last matching pattern wins; '!' re-includes."""
    ignored = False
    for line in (REPO / ".dockerignore").read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        negate = line.startswith("!")
        pattern = line[1:] if negate else line
        parts = path.split("/")
        prefixes = ["/".join(parts[: i + 1]) for i in range(len(parts))]
        if any(fnmatch.fnmatch(p, pattern) for p in prefixes):
            ignored = not negate
    return ignored


def test_everything_the_image_copies_is_in_the_build_context():
    copied = []
    for line in (REPO / "Dockerfile").read_text().splitlines():
        if line.startswith("COPY "):
            copied += line.split()[1:-1]
    assert "infra/worker-init.sh" in copied
    for path in copied:
        if "[" in path:  # a glob: an optional file (e.g. DEPLOYED_COMMI[T], written at deploy)
            continue
        assert (REPO / path).exists(), path
        assert not _ignored(path), f"{path} is excluded by .dockerignore"
