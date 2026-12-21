# syntax=docker/dockerfile:1.7
# Base images are pinned by digest (KI-014); the tag is kept for readers. CI updates both (14d).
FROM node:22-alpine@sha256:2dcba0c1231f6aeb65339ab6c76a46f4c1e5f697de5a48243abdcbf50edbc498 AS build
ENV COREPACK_ENABLE_DOWNLOAD_PROMPT=0
RUN corepack enable
WORKDIR /src
COPY package.json pnpm-lock.yaml ./
RUN pnpm install --frozen-lockfile
COPY . .
RUN pnpm build

FROM nginxinc/nginx-unprivileged:1.29-alpine@sha256:0c79d56aee561a1d81c63f00eee5fb5fe29279560cdc55e91425133104c7fbe6 AS runtime
# Apply Alpine security updates published after the base image was built.
USER root
RUN apk upgrade --no-cache
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY security-headers.conf.template /etc/nginx/security-headers.conf.template
COPY --chmod=0755 docker-entrypoint.d/15-datacore-headers.sh /docker-entrypoint.d/15-datacore-headers.sh
COPY --from=build /src/dist /usr/share/nginx/html
USER 101
EXPOSE 8080
