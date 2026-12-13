# RepoMind Frontend – Dockerfile
# =================================
# Multi-stage: build React app, then serve with Nginx
#
# Stage 1: Node build environment — compiles TypeScript, bundles assets
# Stage 2: Nginx — serves the static files, proxies /api to backend

# ---- Stage 1: Build ----
FROM node:20-alpine AS builder

WORKDIR /app

# Copy package files first (layer caching)
COPY package.json package-lock.json ./

RUN npm ci --no-audit --no-fund

# Copy source code and build
COPY . .
RUN npm run build

# ---- Stage 2: Nginx Runtime ----
FROM nginx:alpine AS runtime

# Copy built assets from stage 1
COPY --from=builder /app/dist /usr/share/nginx/html

# Copy Nginx configuration
COPY nginx.conf /etc/nginx/templates/default.conf.template

# Compose uses the in-network backend name; hosted platforms can override both
# values at runtime without baking deployment URLs into the frontend image.
ENV BACKEND_URL=http://backend:8000 \
    NGINX_PORT=80

# Expose port 80
EXPOSE 80

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD wget -qO- http://127.0.0.1:${NGINX_PORT}/ >/dev/null || exit 1

CMD ["nginx", "-g", "daemon off;"]
