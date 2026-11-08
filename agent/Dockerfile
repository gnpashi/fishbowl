# Base image for agent containers. Stage 4 adds the minimal agent on top of it.
# Agents run as uid 1000 with no capabilities; /workspace is the only place they own.
FROM python:3.12-slim

RUN useradd --uid 1000 --create-home --shell /bin/bash agent \
    && mkdir /workspace \
    && chown agent:agent /workspace

WORKDIR /workspace
USER agent
CMD ["sleep", "infinity"]
