FROM node:22-bookworm-slim AS build

WORKDIR /app

COPY package.json tsconfig.base.json ./
COPY packages/core/package.json packages/core/package.json
COPY apps/api/package.json apps/api/package.json
RUN npm install

COPY packages/core packages/core
COPY apps/api apps/api
COPY db db

RUN rm -rf packages/core/dist apps/api/dist packages/core/tsconfig.tsbuildinfo apps/api/tsconfig.tsbuildinfo
RUN npm --workspace @climbing-guide/core run build
RUN npm --workspace @climbing-guide/api run build

FROM node:22-bookworm-slim AS runtime

WORKDIR /app
ENV NODE_ENV=production

COPY package.json tsconfig.base.json ./
COPY packages/core/package.json packages/core/package.json
COPY apps/api/package.json apps/api/package.json
RUN npm install --omit=dev

COPY --from=build /app/packages/core/dist packages/core/dist
COPY --from=build /app/apps/api/dist apps/api/dist
COPY db db

EXPOSE 4100
CMD ["sh", "-c", "node apps/api/dist/migrate.js && node apps/api/dist/server.js"]
