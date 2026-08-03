/**
 * Servidor web de teste do Agente de Benefícios.
 *
 * Serve o widget em node/public e encaminha POST /api/chat para a mesma
 * ponte Python utilizada pelo WhatsApp. Não altera nem inicializa o Baileys.
 */
const fs = require("fs");
const http = require("http");
const path = require("path");
const { randomUUID } = require("crypto");
const { URL } = require("url");

// O teste web deve usar o mesmo ambiente do comando
// `.venv/bin/python python/cli_respond.py ...`. PYTHON_BIN continua tendo
// precedência quando o operador configurar outro interpretador.
if (!process.env.PYTHON_BIN) {
  const localPython = process.platform === "win32"
    ? path.resolve(__dirname, "..", ".venv", "Scripts", "python.exe")
    : path.resolve(__dirname, "..", ".venv", "bin", "python");
  if (fs.existsSync(localPython)) process.env.PYTHON_BIN = localPython;
}

const { askEngine } = require("./python_bridge");

const PUBLIC_DIR = path.join(__dirname, "public");
const DEFAULT_PORT = 3000;
const MAX_BODY_BYTES = 64 * 1024;

const MIME_TYPES = {
  ".css": "text/css; charset=utf-8",
  ".gif": "image/gif",
  ".html": "text/html; charset=utf-8",
  ".ico": "image/x-icon",
  ".jpeg": "image/jpeg",
  ".jpg": "image/jpeg",
  ".js": "text/javascript; charset=utf-8",
  ".json": "application/json; charset=utf-8",
  ".png": "image/png",
  ".svg": "image/svg+xml",
  ".webp": "image/webp",
};

function sendJson(response, statusCode, payload) {
  response.writeHead(statusCode, {
    "Content-Type": "application/json; charset=utf-8",
    "Cache-Control": "no-store",
  });
  response.end(JSON.stringify(payload));
}

function isolatedUserId(receivedUserId) {
  const normalized = receivedUserId.trim();
  const lower = normalized.toLowerCase();
  const isWebTest = lower === "web"
    || lower === "teste"
    || lower === "test"
    || lower === "usuario_teste"
    || lower.startsWith("web_")
    || lower.startsWith("web-");

  if (!isWebTest) return normalized;
  return `web_user_${Date.now()}_${randomUUID()}`;
}

function readJsonBody(request) {
  return new Promise((resolve, reject) => {
    let body = "";
    let size = 0;
    let rejected = false;

    request.setEncoding("utf8");
    request.on("data", (chunk) => {
      size += Buffer.byteLength(chunk);
      if (size > MAX_BODY_BYTES) {
        if (rejected) return;
        rejected = true;
        const error = new Error("Corpo da requisição excede o limite permitido.");
        error.statusCode = 413;
        reject(error);
        return;
      }
      if (rejected) return;
      body += chunk;
    });
    request.on("end", () => {
      if (rejected) return;
      try {
        resolve(JSON.parse(body || "{}"));
      } catch {
        const error = new Error("JSON inválido.");
        error.statusCode = 400;
        reject(error);
      }
    });
    request.on("error", reject);
  });
}

async function serveStatic(request, requestUrl, response) {
  const requestedPath = requestUrl.pathname === "/" ? "/index.html" : requestUrl.pathname;
  let decodedPath;
  try {
    decodedPath = decodeURIComponent(requestedPath);
  } catch {
    sendJson(response, 400, { error: "Caminho inválido." });
    return;
  }

  const filePath = path.resolve(PUBLIC_DIR, `.${decodedPath}`);
  const relativePath = path.relative(PUBLIC_DIR, filePath);
  if (relativePath.startsWith("..") || path.isAbsolute(relativePath)) {
    sendJson(response, 403, { error: "Acesso negado." });
    return;
  }

  try {
    const stat = await fs.promises.stat(filePath);
    if (!stat.isFile()) throw Object.assign(new Error("Not found"), { code: "ENOENT" });
    response.writeHead(200, {
      "Content-Type": MIME_TYPES[path.extname(filePath).toLowerCase()] || "application/octet-stream",
      "Cache-Control": "no-cache",
      "X-Content-Type-Options": "nosniff",
    });
    if (request.method === "HEAD") {
      response.end();
      return;
    }
    fs.createReadStream(filePath).pipe(response);
  } catch (error) {
    if (error.code === "ENOENT") {
      sendJson(response, 404, { error: "Recurso não encontrado." });
      return;
    }
    console.error("[web] Falha ao servir arquivo:", error);
    sendJson(response, 500, { error: "Erro interno do servidor." });
  }
}

function createServer(engine = askEngine) {
  return http.createServer(async (request, response) => {
    const requestUrl = new URL(request.url, "http://localhost");

    if (requestUrl.pathname === "/api/chat") {
      if (request.method !== "POST") {
        response.setHeader("Allow", "POST");
        sendJson(response, 405, { error: "Método não permitido." });
        return;
      }

      try {
        const body = await readJsonBody(request);
        const receivedUserId = typeof body.userId === "string" ? body.userId.trim() : "";
        const text = typeof body.text === "string" ? body.text.trim() : "";

        if (!receivedUserId || !text) {
          sendJson(response, 400, { error: "Os campos userId e text são obrigatórios." });
          return;
        }

        const userId = isolatedUserId(receivedUserId);
        const result = await engine(userId.slice(0, 128), text.slice(0, 4000));
        sendJson(response, 200, result);
      } catch (error) {
        const statusCode = error.statusCode || 500;
        console.error("[web] Falha em /api/chat:", error.message);
        sendJson(response, statusCode, {
          error: statusCode === 500 ? "Não foi possível processar a mensagem." : error.message,
        });
      }
      return;
    }

    if (request.method !== "GET" && request.method !== "HEAD") {
      sendJson(response, 405, { error: "Método não permitido." });
      return;
    }

    await serveStatic(request, requestUrl, response);
  });
}

if (require.main === module) {
  const port = Number.parseInt(process.env.PORT || "", 10) || DEFAULT_PORT;
  const server = createServer();
  server.listen(port, "0.0.0.0", () => {
    console.log(`[AgenteBeneficios] Widget disponível em http://localhost:${port}`);
  });
}

module.exports = { createServer };
