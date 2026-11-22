# node:22-bookworm-slim
FROM node@sha256:4d676821dff059fd00d277ee4261ef34ea712317fed0737c03941481b5760c96 AS build

WORKDIR /app

COPY package.json package-lock.json tsconfig.base.json ./
COPY packages/core/package.json packages/core/package.json
COPY apps/api/package.json apps/api/package.json
COPY apps/web/package.json apps/web/package.json
COPY apps/development-mobile/package.json apps/development-mobile/package.json

RUN npm ci --workspace @topomare/rockingest-web --include-workspace-root

COPY packages/core packages/core
COPY apps/web apps/web
# The shared guarded builder has no memory limit of its own (2026-11-22: memory.max=max, lifetime peak 5.9 GiB across
# every build): this build's Node heap is capped so it can never be the one that swaps the host.
ENV NODE_OPTIONS=--max-old-space-size=2048
RUN npm --workspace @topomare/rockingest-core run build \
  && npm --workspace @topomare/rockingest-web run build

# Rebuild the exact stable Caddy source with the current Go toolchain and
# explicit module floors. The upstream runtime image currently carries a
# Caddy binary built before these standard-library and module fixes.
FROM docker.io/library/golang@sha256:6860a573025fcd35aba4f1b23e858b1c1dcd425d53fa73562e169a6ab1c2339a AS caddy-builder

ENV CADDY_VERSION=v2.11.4 \
    CADDY_SOURCE_COMMIT=e2eee6a7fce366321294c9c2a79f3146891dcbdf \
    CADDY_X_CRYPTO_VERSION=v0.55.0 \
    CADDY_X_NET_VERSION=v0.58.0 \
    CADDY_X_TEXT_VERSION=v0.41.0 \
    CADDY_GRPC_VERSION=v1.83.2 \
    GOMEMLIMIT=512MiB \
    GOMAXPROCS=1 \
    GOFLAGS=-p=1 \
    GOTOOLCHAIN=local \
    GOPROXY=https://proxy.golang.org \
    GOSUMDB=sum.golang.org

WORKDIR /src/caddy
COPY --from=rockingest-inputs /caddy.tar.gz /tmp/caddy.tar.gz
RUN echo "a593bd7077c76102ca76d19287a5e247d4e359dd67eddbc933f865afd3c131eb  /tmp/caddy.tar.gz" | sha256sum --check --strict
RUN set -eux; \
  tar --extract --gzip --file /tmp/caddy.tar.gz --strip-components=1; \
  rm /tmp/caddy.tar.gz; \
  go get \
    "golang.org/x/crypto@$CADDY_X_CRYPTO_VERSION" \
    "golang.org/x/net@$CADDY_X_NET_VERSION" \
    "golang.org/x/text@$CADDY_X_TEXT_VERSION" \
    "google.golang.org/grpc@$CADDY_GRPC_VERSION"; \
  go mod tidy; \
  go mod verify; \
  test "$(go list -m -f '{{.Version}}' golang.org/x/crypto)" = "$CADDY_X_CRYPTO_VERSION"; \
  test "$(go list -m -f '{{.Version}}' golang.org/x/net)" = "$CADDY_X_NET_VERSION"; \
  test "$(go list -m -f '{{.Version}}' golang.org/x/text)" = "$CADDY_X_TEXT_VERSION"; \
  test "$(go list -m -f '{{.Version}}' google.golang.org/grpc)" = "$CADDY_GRPC_VERSION"; \
  CGO_ENABLED=0 GOOS=linux GOARCH=amd64 go build \
    -buildvcs=false -trimpath \
    -ldflags="-s -w -buildid= -X github.com/caddyserver/caddy/v2.CustomVersion=$CADDY_VERSION" \
    -o /usr/local/bin/caddy ./cmd/caddy; \
  test "$(/usr/local/bin/caddy version)" = "$CADDY_VERSION"

# caddy:2-alpine
FROM caddy@sha256:98eb57d882ccd5213d1688764db10c1ca2c58a1ca3a6717a3411ad798f7a423a

ENV HOME=/tmp/caddy-home

COPY apps/web/Caddyfile /etc/caddy/Caddyfile
COPY --from=build /app/apps/web/dist /srv
COPY --from=caddy-builder --chown=0:0 --chmod=0755 /usr/local/bin/caddy /usr/bin/caddy
RUN set -eux; \
  apk upgrade --no-cache; \
  test "$(/usr/bin/caddy version)" = "v2.11.4"; \
  test -z "$(getcap /usr/bin/caddy)"

USER 62005:62005
EXPOSE 8080
