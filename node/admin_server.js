const http = require("http");
const QRCode = require("qrcode");
const config = require("./config");
const { operationalLogger } = require("./operational_logger");

function parseCsv(value) {
  return String(value || "")
    .split(",")
    .map((item) => item.trim().toLowerCase())
    .filter(Boolean);
}

function normalizeEmail(value) {
  const raw = String(value || "").trim();
  const withoutProvider = raw.includes(":") ? raw.split(":").pop() : raw;
  return withoutProvider.toLowerCase();
}

function normalizeBasePath(value = "") {
  const trimmed = String(value || "").trim();
  if (!trimmed || trimmed === "/") return "";
  return `/${trimmed.replace(/^\/+|\/+$/g, "")}`;
}

function stripBasePath(pathname, basePath) {
  if (!basePath) return pathname;
  if (pathname === basePath) return "/";
  if (pathname.startsWith(`${basePath}/`)) {
    return pathname.slice(basePath.length) || "/";
  }
  return pathname;
}

function getAuthenticatedEmail(request) {
  return normalizeEmail(
    request.headers["x-goog-authenticated-user-email"]
    || request.headers["x-forwarded-email"]
    || request.headers["x-user-email"]
    || request.headers["x-magnum-user-email"]
  );
}

function createAccessControl(options = {}) {
  const adminEmails = new Set(parseCsv(
    options.adminEmails ?? process.env.APP_ADMIN_EMAILS ?? process.env.ADMIN_EMAILS
  ));
  const userEmails = new Set(parseCsv(
    options.userEmails ?? process.env.APP_USER_EMAILS ?? process.env.USER_EMAILS
  ));
  const allowedDomain = String(options.allowedDomain ?? process.env.APP_ALLOWED_DOMAIN ?? "")
    .trim()
    .toLowerCase();
  const allowAnonymous = options.allowAnonymous
    ?? process.env.APP_ALLOW_ANONYMOUS === "true"
    ?? false;

  return {
    authorize(request) {
      const email = getAuthenticatedEmail(request);
      if (!email && allowAnonymous) return { allowed: true, email: "local", role: "admin" };
      if (!email) return { allowed: false, statusCode: 401, reason: "missing_authenticated_email" };
      if (adminEmails.has(email)) return { allowed: true, email, role: "admin" };
      if (userEmails.has(email)) return { allowed: true, email, role: "user" };
      if (allowedDomain && email.endsWith(`@${allowedDomain}`)) {
        return { allowed: true, email, role: "user" };
      }
      return { allowed: false, statusCode: 403, email, reason: "email_not_authorized" };
    },
  };
}

function sendJson(response, statusCode, payload) {
  response.writeHead(statusCode, {
    "content-type": "application/json; charset=utf-8",
    "cache-control": "no-store",
  });
  response.end(JSON.stringify(payload));
}

function sendHtml(response, statusCode, html) {
  response.writeHead(statusCode, {
    "content-type": "text/html; charset=utf-8",
    "cache-control": "no-store",
  });
  response.end(html);
}

function requireRole(request, response, accessControl, role = "user") {
  const user = accessControl.authorize(request);
  if (!user.allowed) {
    sendJson(response, user.statusCode || 403, {
      error: user.reason || "forbidden",
      email: user.email || null,
    });
    return null;
  }
  if (role === "admin" && user.role !== "admin") {
    sendJson(response, 403, { error: "admin_required", email: user.email });
    return null;
  }
  return user;
}

async function buildSessionPayload(user, getConnectionManager) {
  const manager = getConnectionManager?.();
  const stats = manager?.getStats?.() || { status: "starting" };
  const qr = user.role === "admin" ? manager?.getLatestQr?.() : null;
  return {
    user,
    whatsapp: stats,
    qr: qr ? {
      generatedAt: qr.generatedAt,
      dataUrl: await QRCode.toDataURL(qr.value, { margin: 1, width: 280 }),
    } : null,
  };
}

function renderApp(basePath = "") {
  const apiBase = basePath || "";
  return `<!doctype html>
<html lang="pt-BR">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Agente Beneficio</title>
  <style>
    :root { color-scheme: light; --nav:#1f2f42; --accent:#e30613; --line:#d6e0eb; --text:#071a33; --muted:#526985; }
    * { box-sizing: border-box; }
    body { margin:0; font-family: Arial, sans-serif; background:#f2f5f9; color:var(--text); }
    header { height:64px; background:var(--nav); color:#fff; display:flex; align-items:center; justify-content:space-between; padding:0 28px; }
    .brand { display:flex; gap:12px; align-items:center; font-weight:700; letter-spacing:.02em; }
    .mark { width:28px; height:28px; border-radius:6px; background:var(--accent); display:grid; place-items:center; }
    main { max-width:1120px; margin:0 auto; padding:32px 20px; }
    .eyebrow { color:var(--accent); font-size:12px; font-weight:700; letter-spacing:.08em; text-transform:uppercase; }
    h1 { margin:8px 0 4px; font-size:30px; }
    p { color:var(--muted); }
    .grid { display:grid; grid-template-columns: 1fr 360px; gap:18px; margin-top:24px; }
    .panel { background:#fff; border:1px solid var(--line); border-radius:8px; padding:22px; }
    dl { display:grid; grid-template-columns:170px 1fr; gap:12px; margin:0; }
    dt { color:#425875; font-weight:700; }
    dd { margin:0; }
    .status { display:inline-block; border-radius:999px; padding:6px 10px; font-weight:700; background:#e9f2ff; color:#174c91; }
    .status.open { background:#e4f8ed; color:#08743f; }
    .status.qr { background:#fff7df; color:#7a5200; }
    .qrbox { display:grid; min-height:310px; place-items:center; border:1px dashed var(--line); border-radius:8px; background:#fbfdff; }
    .qrbox img { width:280px; height:280px; }
    button { border:1px solid #b8c7d8; background:#fff; color:#09213d; border-radius:6px; height:42px; padding:0 14px; font-weight:700; cursor:pointer; }
    button.primary { background:var(--accent); border-color:var(--accent); color:#fff; }
    button:disabled { opacity:.55; cursor:not-allowed; }
    .actions { display:flex; gap:10px; margin-top:18px; flex-wrap:wrap; }
    .note { font-size:13px; color:var(--muted); margin-top:14px; }
    @media (max-width: 860px) { .grid { grid-template-columns:1fr; } header { padding:0 16px; } }
  </style>
</head>
<body>
  <header>
    <div class="brand"><span class="mark">A</span><span>MAGNUM BENEFICIOS</span></div>
    <span id="identity">Carregando...</span>
  </header>
  <main>
    <span class="eyebrow">Operacao WhatsApp</span>
    <h1>Agente Beneficio</h1>
    <p>Monitore a conexao do bot e realize o pareamento do WhatsApp quando um novo QR Code for necessario.</p>
    <section class="grid">
      <div class="panel">
        <h2>Status da conexao</h2>
        <dl>
          <dt>Status</dt><dd><span id="status" class="status">carregando</span></dd>
          <dt>Geracao</dt><dd id="generation">-</dd>
          <dt>Ultima abertura</dt><dd id="lastOpenAt">-</dd>
          <dt>Ultima atualizacao</dt><dd id="lastConnectionUpdateAt">-</dd>
          <dt>Reconexao agendada</dt><dd id="reconnectScheduled">-</dd>
        </dl>
        <div class="actions">
          <button id="refresh">Atualizar</button>
          <button id="reset" class="primary" disabled>Gerar novo QR</button>
        </div>
        <div class="note" id="message"></div>
      </div>
      <div class="panel">
        <h2>QR Code</h2>
        <div class="qrbox" id="qrbox">Aguardando QR Code...</div>
        <div class="note" id="qrmeta"></div>
      </div>
    </section>
  </main>
  <script>
    const statusEl = document.getElementById('status');
    const resetButton = document.getElementById('reset');
    const messageEl = document.getElementById('message');
    const qrBox = document.getElementById('qrbox');
    const fields = ['generation','lastOpenAt','lastConnectionUpdateAt','reconnectScheduled'];
    function formatDate(value) {
      if (!value) return '-';
      const date = typeof value === 'number' ? new Date(value) : new Date(value);
      return Number.isNaN(date.getTime()) ? '-' : date.toLocaleString('pt-BR');
    }
    async function load() {
      const response = await fetch('${apiBase}/api/session', { cache: 'no-store' });
      if (!response.ok) throw new Error('Falha ao consultar sessao');
      const data = await response.json();
      document.getElementById('identity').textContent = data.user.email + ' | ' + data.user.role;
      const status = data.whatsapp.status || 'starting';
      statusEl.textContent = status;
      statusEl.className = 'status ' + status;
      document.getElementById('generation').textContent = data.whatsapp.generation ?? '-';
      document.getElementById('lastOpenAt').textContent = formatDate(data.whatsapp.lastOpenAt);
      document.getElementById('lastConnectionUpdateAt').textContent = formatDate(data.whatsapp.lastConnectionUpdateAt);
      document.getElementById('reconnectScheduled').textContent = data.whatsapp.reconnectScheduled ? 'Sim' : 'Nao';
      resetButton.disabled = data.user.role !== 'admin';
      if (data.qr?.dataUrl) {
        qrBox.innerHTML = '<img alt="QR Code do WhatsApp" src="' + data.qr.dataUrl + '">';
        document.getElementById('qrmeta').textContent = 'Gerado em ' + formatDate(data.qr.generatedAt);
      } else {
        qrBox.textContent = data.user.role === 'admin'
          ? 'Sem QR Code ativo no momento.'
          : 'Disponivel apenas para administradores.';
        document.getElementById('qrmeta').textContent = '';
      }
      messageEl.textContent = '';
    }
    document.getElementById('refresh').addEventListener('click', () => load().catch((error) => { messageEl.textContent = error.message; }));
    resetButton.addEventListener('click', async () => {
      resetButton.disabled = true;
      messageEl.textContent = 'Solicitando novo QR Code...';
      const response = await fetch('${apiBase}/api/whatsapp/reset-session', { method: 'POST' });
      if (!response.ok) messageEl.textContent = 'Nao foi possivel reiniciar a sessao.';
      setTimeout(() => load().catch((error) => { messageEl.textContent = error.message; }), 1200);
    });
    load().catch((error) => { messageEl.textContent = error.message; });
    setInterval(() => load().catch(() => {}), 5000);
  </script>
</body>
</html>`;
}

function startAdminServer(options = {}) {
  const rawPort = options.port ?? process.env.PORT;
  if (!rawPort) return null;
  const port = Number(rawPort);
  if (!Number.isInteger(port) || port <= 0) {
    throw new Error(`PORT invalida para o painel: ${rawPort}`);
  }
  const logger = options.logger || operationalLogger;
  const accessControl = options.accessControl || createAccessControl(options);
  const getConnectionManager = options.getConnectionManager || (() => null);
  const basePath = normalizeBasePath(options.basePath ?? process.env.APP_BASE_PATH);

  const server = http.createServer((request, response) => {
    Promise.resolve().then(async () => {
      const url = new URL(request.url, `http://${request.headers.host || "localhost"}`);
      const pathname = stripBasePath(url.pathname, basePath);
      if (request.method === "GET" && pathname === "/healthz") {
        sendJson(response, 200, { ok: true, service: config.get("app.name", "AgenteBeneficios") });
        return;
      }
      if (request.method === "GET" && (pathname === "/" || pathname === "/admin")) {
        const user = requireRole(request, response, accessControl);
        if (!user) return;
        sendHtml(response, 200, renderApp(basePath));
        return;
      }
      if (request.method === "GET" && pathname === "/api/session") {
        const user = requireRole(request, response, accessControl);
        if (!user) return;
        sendJson(response, 200, await buildSessionPayload(user, getConnectionManager));
        return;
      }
      if (request.method === "POST" && pathname === "/api/whatsapp/reset-session") {
        const user = requireRole(request, response, accessControl, "admin");
        if (!user) return;
        const manager = getConnectionManager();
        if (!manager?.resetSession) {
          sendJson(response, 409, { error: "whatsapp_manager_not_ready" });
          return;
        }
        sendJson(response, 200, await manager.resetSession("admin_panel"));
        return;
      }
      sendJson(response, 404, { error: "not_found" });
    }).catch((error) => {
      logger.error("admin_server_request_failed", { error });
      sendJson(response, 500, { error: "internal_error" });
    });
  });

  server.listen(port, "0.0.0.0", () => {
    console.log(`[AgenteBeneficios] Painel HTTP ativo na porta ${port}.`);
  });
  return server;
}

module.exports = {
  createAccessControl,
  getAuthenticatedEmail,
  normalizeBasePath,
  normalizeEmail,
  startAdminServer,
  stripBasePath,
};
