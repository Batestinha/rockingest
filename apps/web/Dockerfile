# node:22-bookworm-slim
FROM node@sha256:6c74791e557ce11fc957704f6d4fe134a7bc8d6f5ca4403205b2966bd488f6b3 AS build

WORKDIR /app

COPY package.json package-lock.json tsconfig.base.json ./
COPY packages/core/package.json packages/core/package.json
COPY apps/api/package.json apps/api/package.json
COPY apps/web/package.json apps/web/package.json
COPY apps/development-mobile/package.json apps/development-mobile/package.json

RUN npm ci --workspace @topomare/rockingest-web --include-workspace-root

COPY apps/web apps/web
RUN npm --workspace @topomare/rockingest-web run build

# caddy:2-alpine
FROM caddy@sha256:224f38ecbc1996eb5c70d8c1c1aa28ea6821371278a0e971993d315e036ed734

ENV XDG_CONFIG_HOME=/tmp/caddy-config \
    XDG_DATA_HOME=/tmp/caddy-data

COPY apps/web/Caddyfile /etc/caddy/Caddyfile
COPY --from=build /app/apps/web/dist /srv
RUN setcap -r /usr/bin/caddy

USER 10001:10001
EXPOSE 8080
