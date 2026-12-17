# syntax=docker/dockerfile:1.7
# DataCore backup image (Phase 14c, D-106): the backend image plus pg_dump/pg_restore 17 and
# age. Used only by the `backup` and `restore` services (compose profile "ops").
#   docker build --build-arg BASE=datacore-backend:<version> -t datacore-backup:<version> deployment/backup
ARG BASE=datacore-backend:dev
FROM ${BASE}
USER root
RUN apt-get update \
    && apt-get install -y --no-install-recommends postgresql-client-17 age \
    && rm -rf /var/lib/apt/lists/*
USER 10001
