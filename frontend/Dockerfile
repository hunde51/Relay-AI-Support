# ── Stage 1: install dependencies ─────────────────────────────────────────────
FROM oven/bun:1.3 AS deps

WORKDIR /app

# Copy manifests first so this layer is cached unless they change
COPY package.json bun.lock* ./

RUN bun install --frozen-lockfile

# ── Stage 2: build ─────────────────────────────────────────────────────────────
FROM oven/bun:1.3 AS builder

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
FROM oven/bun:1.3 AS runtime

WORKDIR /app

# Only copy the production output
COPY --from=builder /app/dist ./dist
COPY --from=builder /app/node_modules ./node_modules
COPY --from=builder /app/package.json ./package.json
COPY serve.mjs ./

# Non-root user that comes with the image; it only needs to read the files
USER bun

EXPOSE 3000

# Sends the static files and renders the pages
CMD ["bun", "serve.mjs"]
