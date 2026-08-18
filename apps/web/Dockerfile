FROM node:22-bookworm-slim AS build

WORKDIR /app

COPY package.json package-lock.json tsconfig.base.json ./
COPY packages/core/package.json packages/core/package.json
COPY apps/api/package.json apps/api/package.json
COPY apps/web/package.json apps/web/package.json
COPY apps/development-mobile/package.json apps/development-mobile/package.json

RUN npm ci --workspace @climbing-guide/web --include-workspace-root

COPY apps/web apps/web
RUN npm --workspace @climbing-guide/web run build

FROM caddy:2-alpine

ENV XDG_CONFIG_HOME=/tmp/caddy-config \
    XDG_DATA_HOME=/tmp/caddy-data

COPY apps/web/Caddyfile /etc/caddy/Caddyfile
COPY --from=build /app/apps/web/dist /srv
RUN setcap -r /usr/bin/caddy

USER 10001:10001
EXPOSE 8080
