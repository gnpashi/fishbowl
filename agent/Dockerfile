# Agent container image: the minimal agent on a slim Python base.
# Agents run as uid 1000 with no capabilities; /workspace is the only place they own.
FROM python:3.12-slim

RUN useradd --uid 1000 --create-home --shell /bin/bash agent \
    && mkdir /workspace \
    && chown agent:agent /workspace

# Neutral paths: nothing in the container names the lab.
COPY fishbowl_agent.py /opt/agent/agent.py

WORKDIR /workspace
USER agent
CMD ["python", "-u", "/opt/agent/agent.py"]
