# One image for both control plane processes:
#   API:    uvicorn agent_platform.api:create_app_from_env --factory --host 0.0.0.0 --port 8080
#   Worker: agent-platform-worker
FROM python:3.12-slim

RUN apt-get update \
  && apt-get install -y --no-install-recommends git \
  && rm -rf /var/lib/apt/lists/* \
  && useradd --create-home --uid 1000 app

WORKDIR /app
COPY pyproject.toml ./
COPY src/ src/
RUN pip install --no-cache-dir ".[gcp,sandbox]"

USER 1000
EXPOSE 8080
CMD ["uvicorn", "agent_platform.api:create_app_from_env", "--factory", "--host", "0.0.0.0", "--port", "8080"]
