# ── Stage 1: install dependencies ─────────────────────────────────────────────
FROM oven/bun:1.1 AS deps

WORKDIR /app

# Copy manifests first so this layer is cached unless they change
COPY package.json bun.lock* ./

RUN bun install --frozen-lockfile

# ── Stage 2: build ─────────────────────────────────────────────────────────────
FROM oven/bun:1.1 AS builder

WORKDIR /app

COPY --from=deps /app/node_modules ./node_modules
COPY . .

# Inject the backend URL at build time (override in docker-compose if needed)
ARG VITE_API_BASE_URL=http://backend:8000
ENV VITE_API_BASE_URL=$VITE_API_BASE_URL
# WebSocket address the browser uses
ARG VITE_WS_BASE_URL=ws://localhost:8000
ENV VITE_WS_BASE_URL=$VITE_WS_BASE_URL

RUN bun run build

# ── Stage 3: runtime ───────────────────────────────────────────────────────────
FROM oven/bun:1.1 AS runtime

WORKDIR /app

# Only copy the production output
COPY --from=builder /app/dist ./dist
COPY --from=builder /app/node_modules ./node_modules
COPY --from=builder /app/package.json ./package.json

# Non-root user
RUN addgroup --system app && adduser --system --ingroup app --no-create-home app \
    && chown -R app:app /app
USER app

EXPOSE 3000

# TanStack Start SSR server listens on port 3000 by default
CMD ["bun", "run", "dist/server/server.js"]
