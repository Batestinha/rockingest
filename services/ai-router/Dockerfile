FROM docker.io/library/node@sha256:4b150b48b4116e2a22f2c39cc27025fbf4f153e2078fd3b14d159fdb5c7279da
RUN apt-get update && apt-get install -y --no-install-recommends bsdutils ca-certificates && rm -rf /var/lib/apt/lists/* \
 && npm install -g @openai/codex@0.174.0 @anthropic-ai/claude-code@2.1.286
WORKDIR /app/services/ai-router
COPY packages/core/src/providerRegistry.json /app/packages/core/src/
COPY services/ai-router/*.mjs ./
USER 62015:10001
CMD ["node","service.mjs"]
