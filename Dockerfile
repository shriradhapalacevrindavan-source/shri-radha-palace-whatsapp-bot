FROM node:22-slim
RUN apt-get update && apt-get install -y --no-install-recommends python3 ca-certificates \
  && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --omit=dev
COPY src ./src
COPY asiatech_client.py ./asiatech_client.py
COPY config.example.json ./config.example.json
ENV NODE_ENV=production PORT=8080 BOT_STATE_DIR=/data
RUN mkdir -p /data
EXPOSE 8080
CMD ["node", "src/index.mjs"]
