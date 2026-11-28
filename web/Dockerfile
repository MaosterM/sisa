# --- Stage 1: Build Vite React SPA ---
FROM node:22-alpine AS builder

WORKDIR /app

COPY package.json package-lock.json ./
RUN npm ci

COPY . .
RUN npm run build

# --- Stage 2: Serve Static Assets via Nginx ---
FROM nginx:1.27-alpine

COPY --from=builder /app/dist /usr/share/nginx/html

# Fallback standalone SPA config; Compose mounts infra/nginx/web.conf over this path
RUN printf '%s\n' \
  'server {' \
  '  listen 4173;' \
  '  server_name _;' \
  '  root /usr/share/nginx/html;' \
  '  index index.html;' \
  '  location = /sw.js {' \
  '    add_header Cache-Control "no-cache, no-store, must-revalidate";' \
  '    try_files $uri =404;' \
  '  }' \
  '  location /assets/ {' \
  '    add_header Cache-Control "public, max-age=31536000, immutable";' \
  '    try_files $uri =404;' \
  '  }' \
  '  location / {' \
  '    try_files $uri $uri/ /index.html;' \
  '  }' \
  '}' > /etc/nginx/conf.d/default.conf

EXPOSE 4173

HEALTHCHECK --interval=10s --timeout=5s --start-period=5s --retries=3 \
  CMD ["wget", "-q", "-O", "/dev/null", "http://127.0.0.1:4173/"]

CMD ["nginx", "-g", "daemon off;"]
