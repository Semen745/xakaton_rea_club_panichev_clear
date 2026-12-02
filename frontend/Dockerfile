FROM node:20-alpine AS builder
WORKDIR /app
COPY package.json package-lock.json ./
ENV NODE_OPTIONS=--dns-result-order=ipv4first
ARG NPM_REGISTRY=https://registry.npmmirror.com
RUN sed -i "s|https://registry.npmjs.org|$NPM_REGISTRY|g" package-lock.json \
    && npm ci --registry="$NPM_REGISTRY" --maxsockets=4 --fetch-timeout=30000 --no-audit --no-fund
COPY . .
ARG VITE_API_URL=/api
RUN npm run build

FROM nginx:1.27-alpine
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=builder /app/dist /usr/share/nginx/html
EXPOSE 80
CMD ["nginx", "-g", "daemon off;"]
