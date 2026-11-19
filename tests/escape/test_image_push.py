"""Copying an image to a worker across Docker's two image stores (PLAN.md, stage 11).

The control server's Docker 29 may use the containerd store; a worker uses the classic
one (overlay2, for per-agent disk quotas). The same image then has two ids, and the third
real worker run was refused with "image ... on the worker is not the one sent". Images
are compared by their layers and run settings instead (image_fingerprint).

Needs a second, classic-store Docker daemon: set FISHBOWL_CLASSIC_DOCKER to its socket
(e.g. unix:///var/run/docker-classic.sock). Skipped without it.
"""

import contextlib
import os
from pathlib import Path

import pytest

docker = pytest.importorskip("docker")

from lab.runner.hosts import image_fingerprint, push_images  # noqa: E402

pytestmark = [pytest.mark.docker]
REPO = Path(__file__).resolve().parents[2]
IMAGE = "fishbowl-agent:test"


def test_an_image_crosses_from_the_containerd_store_to_the_classic_one():
    url = os.environ.get("FISHBOWL_CLASSIC_DOCKER")
    if not url:
        pytest.skip("no classic-store Docker daemon (FISHBOWL_CLASSIC_DOCKER)")
    src, dst = docker.from_env(), docker.DockerClient(base_url=url)
    if dst.info().get("Driver") != "overlay2":
        pytest.skip("FISHBOWL_CLASSIC_DOCKER is not a classic-store daemon")
    src.images.build(path=str(REPO / "agent"), tag=IMAGE, rm=True)
    with contextlib.suppress(docker.errors.ImageNotFound):
        dst.images.remove(IMAGE, force=True)
    push_images(src, dst, [IMAGE])  # raised RunnerError before the fix
    a, b = src.images.get(IMAGE), dst.images.get(IMAGE)
    assert image_fingerprint(a) == image_fingerprint(b)
    push_images(src, dst, [IMAGE])  # already there: no copy, no error
