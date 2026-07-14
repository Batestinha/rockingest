FROM node:22-bookworm-slim AS build

WORKDIR /app

COPY package.json tsconfig.base.json ./
COPY packages/core/package.json packages/core/package.json
COPY apps/web/package.json apps/web/package.json
RUN npm install

COPY packages/core packages/core
COPY apps/web apps/web

RUN npm --workspace @climbing-guide/core run build
RUN npm --workspace @climbing-guide/web run build

FROM node:22-bookworm-slim AS runtime

WORKDIR /app
COPY package.json tsconfig.base.json ./
COPY apps/web/package.json apps/web/package.json
COPY apps/web/vite.config.ts apps/web/vite.config.ts
RUN npm install --omit=dev
COPY --from=build /app/apps/web/dist apps/web/dist

EXPOSE 5174
CMD ["npm", "--workspace", "@climbing-guide/web", "run", "preview"]
