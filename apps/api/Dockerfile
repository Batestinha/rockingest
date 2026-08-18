FROM node:22-bookworm-slim AS build

WORKDIR /app

COPY package.json package-lock.json tsconfig.base.json ./
COPY packages/core/package.json packages/core/package.json
COPY apps/api/package.json apps/api/package.json
COPY apps/web/package.json apps/web/package.json
COPY apps/development-mobile/package.json apps/development-mobile/package.json
RUN npm ci --workspace @climbing-guide/core --workspace @climbing-guide/api

COPY packages/core packages/core
COPY apps/api apps/api
COPY db db

RUN rm -rf packages/core/dist apps/api/dist packages/core/tsconfig.tsbuildinfo apps/api/tsconfig.tsbuildinfo
RUN npm --workspace @climbing-guide/core run build
RUN npm --workspace @climbing-guide/api run build

FROM node:22-bookworm-slim AS runtime

WORKDIR /app
ENV NODE_ENV=production

COPY package.json package-lock.json tsconfig.base.json ./
COPY packages/core/package.json packages/core/package.json
COPY apps/api/package.json apps/api/package.json
COPY apps/web/package.json apps/web/package.json
COPY apps/development-mobile/package.json apps/development-mobile/package.json
RUN npm ci --omit=dev --workspace @climbing-guide/core --workspace @climbing-guide/api

RUN groupadd --gid 10001 climbing-ingest \
  && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin climbing-ingest

COPY --chown=10001:10001 --from=build /app/packages/core/dist packages/core/dist
COPY --chown=10001:10001 --from=build /app/apps/api/dist apps/api/dist
COPY --chown=10001:10001 db db

USER 10001:10001
EXPOSE 4100
CMD ["sh", "-c", "node apps/api/dist/migrate.js && node apps/api/dist/server.js"]
