# syntax=docker/dockerfile:1

# ==========================================
# Stage 1: Build de produção (React 19 + Vite 8)
# Multiarch oficial: amd64 / arm64
# ==========================================
FROM node:22-alpine AS builder

WORKDIR /app

COPY package.json package-lock.json ./
RUN npm ci

COPY . .

# Deixe VITE_API_URL vazio para que o frontend use /api na mesma origem (proxy Nginx).
# Nenhum segredo privado deve ser passado para o build do frontend.
ARG VITE_API_URL=""
ARG VITE_BASE_PATH="/"
ENV VITE_API_URL=$VITE_API_URL \
    VITE_BASE_PATH=$VITE_BASE_PATH

RUN npm run build

# ==========================================
# Stage 2: Servidor estático + Proxy /api (Nginx)
# Multiarch oficial: amd64 / arm64
# ==========================================
FROM nginx:1.27-alpine AS runtime

COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=builder /app/dist /usr/share/nginx/html

EXPOSE 80

HEALTHCHECK --interval=15s --timeout=5s --start-period=10s --retries=3 \
    CMD wget -qO- http://127.0.0.1/healthz > /dev/null || exit 1

CMD ["nginx", "-g", "daemon off;"]
