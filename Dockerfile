# Image for the lab services (admin, gateway). Agents get their own image later (agent/).
FROM python:3.12-slim

RUN pip install --no-cache-dir uv==0.11.32

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH=/opt/venv/bin:$PATH \
    PYTHONUNBUFFERED=1

WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project
COPY lab ./lab
# The commit deployed (written by infra/deploy-here.sh / deploy-vps.sh; the glob makes it
# optional): shown in the UI and recorded with each run.
COPY README.md DEPLOYED_COMMI[T] ./
COPY providers.yaml ./providers.yaml
# Evaluation suites and their hidden tests: lab side only (never in an agent's image).
COPY eval_suites ./eval_suites
# Example experiment designs (YAML), offered in New run.
COPY designs ./designs
# A cloud worker's first-boot script: the fleet service fills it in (lab/fleet/worker_init.py).
COPY infra/worker-init.sh ./infra/worker-init.sh
RUN uv sync --frozen --no-dev

# /fleet and /worker-certs: the fleet service's volumes (owned by the lab user when first made)
RUN useradd --system --uid 10001 --home-dir /app lab && mkdir -p /data /fleet /worker-certs \
    && chown lab /data /fleet /worker-certs && chmod 700 /fleet /worker-certs
USER lab
