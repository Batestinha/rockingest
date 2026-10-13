# node:22-bookworm-slim
FROM node@sha256:4d676821dff059fd00d277ee4261ef34ea712317fed0737c03941481b5760c96 AS build

WORKDIR /app

COPY package.json package-lock.json tsconfig.base.json ./
COPY packages/core/package.json packages/core/package.json
COPY apps/api/package.json apps/api/package.json
COPY apps/web/package.json apps/web/package.json
COPY apps/development-mobile/package.json apps/development-mobile/package.json
RUN npm ci --workspace @topomare/rockingest-core --workspace @topomare/rockingest-api

COPY packages/core packages/core
COPY apps/api apps/api
COPY db db

RUN rm -rf packages/core/dist apps/api/dist packages/core/tsconfig.tsbuildinfo apps/api/tsconfig.tsbuildinfo
RUN npm --workspace @topomare/rockingest-core run build
RUN npm --workspace @topomare/rockingest-api run build

# node:22-bookworm-slim
FROM node@sha256:4d676821dff059fd00d277ee4261ef34ea712317fed0737c03941481b5760c96 AS runtime

# Keep the pinned base while applying the reviewed Debian PCRE2 security fix.
RUN apt-get update \
  && apt-get install -y --no-install-recommends --only-upgrade libpcre2-8-0=10.42-1+deb12u2 \
  && rm -rf /var/lib/apt/lists/*

WORKDIR /app
ENV NODE_ENV=production

COPY package.json package-lock.json tsconfig.base.json ./
COPY packages/core/package.json packages/core/package.json
COPY apps/api/package.json apps/api/package.json
COPY apps/web/package.json apps/web/package.json
COPY apps/development-mobile/package.json apps/development-mobile/package.json
# Runtime commands invoke node directly. Remove base-image package managers
# after installation so their unused dependency trees cannot become attack
# surface in the production API or migration containers.
RUN npm ci --omit=dev --workspace @topomare/rockingest-core --workspace @topomare/rockingest-api \
  && rm -rf \
    /root/.npm \
    /usr/local/lib/node_modules/npm \
    /usr/local/lib/node_modules/corepack \
    /opt/yarn-v1.22.22 \
  && rm -f \
    /usr/local/bin/corepack \
    /usr/local/bin/npm \
    /usr/local/bin/npx \
    /usr/local/bin/pnpm \
    /usr/local/bin/pnpx \
    /usr/local/bin/yarn \
    /usr/local/bin/yarnpkg

RUN groupadd --gid 62005 rockingest \
  && useradd --uid 62005 --gid 62005 --no-create-home --shell /usr/sbin/nologin rockingest

COPY --chown=62005:62005 --from=build /app/packages/core/dist packages/core/dist
COPY --chown=62005:62005 --from=build /app/apps/api/dist apps/api/dist
COPY --chown=62005:62005 db db
COPY --chown=62005:62005 ops/database ops/database
COPY --chown=62005:62005 ops/production/pending-heavy-work.mjs ops/production/pending-heavy-work.mjs
COPY --chown=62005:62005 ops/production/engine-pending-work.mjs ops/production/pending-heavy-work.mjs

USER 62005:62005
EXPOSE 4100
CMD ["node", "apps/api/dist/engineServer.js"]
