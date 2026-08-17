FROM node:20-bookworm-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends git openssh-client python3 python3-venv python3-pip \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY node/package.json node/package-lock.json ./node/
RUN git config --global url."https://github.com/".insteadOf ssh://git@github.com/ \
    && git config --global url."https://github.com/".insteadOf git@github.com:
RUN npm ci --prefix node --omit=dev

COPY python/requirements.txt ./python/requirements.txt
RUN python3 -m venv /app/.venv \
    && /app/.venv/bin/pip install --no-cache-dir -r python/requirements.txt

COPY . .
ENV NODE_ENV=production AGENTE_ENV=production PYTHON_BIN=/app/.venv/bin/python
CMD ["node", "node/bot.js"]
