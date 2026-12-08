# The agent's shell. It joins the episode's compose network, so it can reach
# the live system (api:8000, db:5432, redis:6379) but never the hidden tests.
FROM python:3.12-slim
RUN apt-get update \
 && apt-get install -y --no-install-recommends curl jq postgresql-client redis-tools procps less \
 && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir httpx pyjwt
ENV PGHOST=db PGUSER=shop PGPASSWORD=shop PGDATABASE=shop \
    API_URL=http://api:8000 REDIS_URL=redis://redis:6379/0
WORKDIR /workspace
CMD ["sleep", "infinity"]
