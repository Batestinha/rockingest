# node:22-bookworm-slim
FROM node@sha256:6c74791e557ce11fc957704f6d4fe134a7bc8d6f5ca4403205b2966bd488f6b3 AS build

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
FROM node@sha256:6c74791e557ce11fc957704f6d4fe134a7bc8d6f5ca4403205b2966bd488f6b3 AS runtime

WORKDIR /app
ENV NODE_ENV=production

COPY package.json package-lock.json tsconfig.base.json ./
COPY packages/core/package.json packages/core/package.json
COPY apps/api/package.json apps/api/package.json
COPY apps/web/package.json apps/web/package.json
COPY apps/development-mobile/package.json apps/development-mobile/package.json
# Runtime commands invoke node directly. Remove base-image package managers
# after installation so their unused dependency trees cannot become attack
# surface in the production API, migration, or model-proxy containers.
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

RUN groupadd --gid 10001 rockingest \
  && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin rockingest

COPY --chown=10001:10001 --from=build /app/packages/core/dist packages/core/dist
COPY --chown=10001:10001 --from=build /app/apps/api/dist apps/api/dist
COPY --chown=10001:10001 db db
COPY --chown=10001:10001 ops/database ops/database

USER 10001:10001
EXPOSE 4100
CMD ["node", "apps/api/dist/server.js"]
