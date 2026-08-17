const { EventEmitter } = require("events");
const fs = require("fs");
const os = require("os");
const path = require("path");
const { spawnSync } = require("child_process");
const {
  BotMessageTracker,
  HistoryReconciliationGate,
  createMessagesUpsertHandler,
  isFreshManualMessage,
} = require("../bot");
const { ConversationManager, STATUS } = require("../conversation_manager");
const {
  WhatsAppConnectionManager,
  WhatsAppSessionExpiredError,
  invalidateSession,
} = require("../login_wpp");
const { MessageBuffer } = require("../message_buffer");
const { PythonBridgeManager } = require("../python_bridge");
const { HealthMonitor } = require("../health_monitor");
const {
  createAccessControl,
  normalizeBasePath,
  normalizeEmail,
  startAdminServer,
  stripBasePath,
} = require("../admin_server");

function assert(condition, message) {
  if (!condition) throw new Error(message);
  console.log(`OK: ${message}`);
}

const silentLogger = {
  info: () => {},
  warn: () => {},
  error: () => {},
};

function wait(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function testHistoricalFromMe() {
  const now = new Date("2026-07-23T12:00:00Z");
  const oldDate = new Date("2026-07-23T11:00:00Z");
  assert(
    !isFreshManualMessage({ messageTimestamp: oldDate.getTime() / 1000 }, oldDate, now),
    "mensagem fromMe antiga não é considerada intervenção humana"
  );

  const manager = new ConversationManager({ persist: false, scheduleTimers: false });
  const handler = createMessagesUpsertHandler(
    manager,
    { push: () => {} },
    new BotMessageTracker()
  );
  const userId = "historical@s.whatsapp.net";
  await handler({
    type: "notify",
    messages: [{
      key: { remoteJid: userId, fromMe: true, id: "OLD_FROM_ME" },
      messageTimestamp: oldDate.getTime() / 1000,
      message: { conversation: "Resposta antiga sincronizada" },
    }],
  });
  assert(
    manager.getStatus(userId) === STATUS.NORMAL,
    "upsert fromMe histórico não pausa o colaborador"
  );
}

async function testSerializedBuffer() {
  let active = 0;
  let maxActive = 0;
  const order = [];
  let releaseFirst;
  const firstGate = new Promise((resolve) => { releaseFirst = resolve; });
  const buffer = new MessageBuffer(async (_userId, text) => {
    active += 1;
    maxActive = Math.max(maxActive, active);
    order.push(`start:${text}`);
    if (text === "primeira") await firstGate;
    order.push(`end:${text}`);
    active -= 1;
  }, { logger: silentLogger });
  buffer.maxMessages = 1;

  buffer.push("same-user", "primeira");
  await wait(10);
  buffer.push("same-user", "segunda");
  await wait(10);
  assert(maxActive === 1, "buffer não executa dois pipelines simultâneos para o mesmo usuário");
  releaseFirst();
  await wait(30);
  assert(
    order.join(",") === "start:primeira,end:primeira,start:segunda,end:segunda",
    "buffer preserva a ordem das perguntas durante processamento lento"
  );
  buffer.stop();
}

function fakeSocket() {
  const ev = new EventEmitter();
  return {
    ev,
    end: () => {},
  };
}

function testBaileysAuthDirCanUseEnvironment() {
  const customAuthDir = path.join(os.tmpdir(), "baileys-auth-env-test");
  const script = "console.log(require('./node/login_wpp').AUTH_DIR)";
  const result = spawnSync(process.execPath, ["-e", script], {
    cwd: path.resolve(__dirname, "..", ".."),
    env: { ...process.env, BAILEYS_AUTH_DIR: customAuthDir },
    encoding: "utf8",
  });
  assert(result.status === 0, "login_wpp carrega com BAILEYS_AUTH_DIR definido");
  assert(
    result.stdout.trim() === path.resolve(customAuthDir),
    "BAILEYS_AUTH_DIR altera o diretório padrão da sessão WhatsApp"
  );
}

function testAdminAccessControl() {
  assert(
    normalizeEmail("accounts.google.com:Rvasconcelos@MagnumTires.com.br")
    === "rvasconcelos@magnumtires.com.br",
    "normalização aceita o header padrão do Google"
  );
  const access = createAccessControl({
    adminEmails: "rvasconcelos@magnumtires.com.br",
    userEmails: "usuario@magnumtires.com.br",
  });
  const admin = access.authorize({
    headers: { "x-goog-authenticated-user-email": "accounts.google.com:rvasconcelos@magnumtires.com.br" },
  });
  assert(admin.allowed && admin.role === "admin", "administrador configurado acessa o painel");
  const user = access.authorize({
    headers: { "x-forwarded-email": "usuario@magnumtires.com.br" },
  });
  assert(user.allowed && user.role === "user", "usuário configurado acessa com perfil usuario");
  const denied = access.authorize({ headers: { "x-forwarded-email": "externo@example.com" } });
  assert(!denied.allowed && denied.statusCode === 403, "e-mail fora da lista é recusado");
}

function testAdminServerRequiresPort() {
  const server = startAdminServer({ port: "", getConnectionManager: () => null });
  assert(server === null, "painel HTTP fica desativado sem PORT");
}

function testAdminServerBasePath() {
  assert(normalizeBasePath("agentebeneficio/") === "/agentebeneficio", "base path é normalizado");
  assert(
    stripBasePath("/agentebeneficio/api/session", "/agentebeneficio") === "/api/session",
    "painel aceita rotas publicadas sob /agentebeneficio"
  );
}

async function testLocalSessionInvalidation() {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), "baileys-session-"));
  const authDir = path.join(tempRoot, "auth_info_baileys");
  fs.mkdirSync(authDir, { recursive: true });
  fs.writeFileSync(path.join(authDir, "creds.json"), "{}", "utf8");

  try {
    const result = await invalidateSession(authDir, silentLogger);
    assert(result.removed === true, "invalidação remove a sessão local existente");
    assert(!fs.existsSync(authDir), "invalidação remove recursivamente os arquivos Baileys");

    const missing = await invalidateSession(authDir, silentLogger);
    assert(missing.removed === false, "sessão local já ausente é tratada sem erro");

    for (const unsafePath of [null, "", "/", "./"]) {
      let rejected = false;
      try {
        await invalidateSession(unsafePath, silentLogger);
      } catch {
        rejected = true;
      }
      assert(rejected, `invalidação recusa caminho inseguro: ${String(unsafePath)}`);
    }
  } finally {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  }
}

async function testCentralBotConnectionCheck() {
  let invalidations = 0;
  const activeManager = new WhatsAppConnectionManager({
    logger: silentLogger,
    invalidateSession: async () => { invalidations += 1; },
  });
  activeManager.socket = { user: { id: "558199999999:1@s.whatsapp.net" } };
  const connectionId = await activeManager.checkBotConnection("central");
  assert(
    connectionId === "558199999999:1@s.whatsapp.net",
    "checagem retorna o ID da conexão central ativa"
  );
  assert(invalidations === 0, "sessão ativa não apaga os arquivos de autenticação");

  const inactiveManager = new WhatsAppConnectionManager({
    authDir: path.join(os.tmpdir(), "auth_info_baileys-inactive-test"),
    logger: silentLogger,
    invalidateSession: async () => { invalidations += 1; },
  });
  let sessionError = null;
  try {
    await inactiveManager.checkBotConnection("central");
  } catch (error) {
    sessionError = error;
  }
  assert(invalidations === 1, "sessão inativa aciona a limpeza local uma única vez");
  assert(
    sessionError instanceof WhatsAppSessionExpiredError
      && sessionError.code === "WHATSAPP_SESSION_EXPIRED"
      && sessionError.statusCode === 403,
    "sessão inativa retorna erro explícito solicitando novo QR Code"
  );
}

async function testReconnectAfterFailedAttempt() {
  let authAttempts = 0;
  let socketCreations = 0;
  const manager = new WhatsAppConnectionManager({
    initialDelaySeconds: 0.01,
    maxDelaySeconds: 0.02,
    backoffFactor: 1,
    logger: silentLogger,
    loadAuth: async () => {
      authAttempts += 1;
      if (authAttempts === 1) throw new Error("rede indisponível");
      return { state: {}, saveCreds: async () => {} };
    },
    fetchVersion: async () => ({ version: [1, 2, 3] }),
    makeSocket: () => {
      socketCreations += 1;
      return fakeSocket();
    },
  });
  await manager.start(() => ({
    cleanup: () => {},
    listenerCounts: { messagesUpsert: 1, messagesReaction: 1, connectionUpdate: 1 },
  }));
  await wait(40);
  assert(authAttempts >= 2, "reconexão continua após a primeira tentativa falhar");
  assert(socketCreations === 1, "uma única tentativa bem-sucedida cria o socket");
  manager.getSocket().ev.emit("connection.update", { connection: "open" });
  await wait(5);
  assert(manager.getStats().status === "open", "socket recuperado chega ao estado open");
  manager.stop();
}

async function testHeartbeatRecoversZombieSocket() {
  const socket = fakeSocket();
  socket.query = async () => { throw new Error("socket sem resposta"); };
  const manager = new WhatsAppConnectionManager({
    initialDelaySeconds: 60,
    maxDelaySeconds: 60,
    heartbeatTimeoutSeconds: 0.01,
    heartbeatFailureThreshold: 2,
    logger: silentLogger,
    loadAuth: async () => ({ state: {}, saveCreds: async () => {} }),
    fetchVersion: async () => ({ version: [1, 2, 3] }),
    makeSocket: () => socket,
  });
  await manager.start(() => ({
    cleanup: () => {},
    listenerCounts: { messagesUpsert: 1, messagesReaction: 1 },
  }));
  socket.ev.emit("connection.update", { connection: "open" });
  await wait(5);
  await manager.probeLiveness();
  assert(manager.getStats().status === "open", "primeira falha de heartbeat não reconecta prematuramente");
  await manager.probeLiveness();
  assert(
    manager.getStats().status === "reconnecting",
    "duas falhas de heartbeat recuperam socket aberto sem eventos"
  );
  manager.stop();
}

async function testConnection405RefreshesCachedVersion() {
  let versionFetches = 0;
  const sockets = [];
  const manager = new WhatsAppConnectionManager({
    initialDelaySeconds: 0.01,
    maxDelaySeconds: 0.01,
    backoffFactor: 1,
    versionRefreshCooldownSeconds: 60,
    logger: silentLogger,
    loadAuth: async () => ({ state: {}, saveCreds: async () => {} }),
    fetchVersion: async () => {
      versionFetches += 1;
      return { version: [2, 3000, versionFetches] };
    },
    makeSocket: () => {
      const socket = fakeSocket();
      sockets.push(socket);
      return socket;
    },
  });
  await manager.start(() => ({ cleanup: () => {}, listenerCounts: {} }));
  assert(versionFetches === 1, "primeiro socket consulta a versão do WhatsApp");
  sockets[0].ev.emit("connection.update", {
    connection: "close",
    lastDisconnect: { error: { output: { statusCode: 405 } } },
  });
  await wait(30);
  assert(
    versionFetches === 2,
    "falha 405 invalida a versão em cache antes da reconexão"
  );
  manager.stop();
}

async function testHistoryReconciliationGate() {
  const processed = [];
  const gate = new HistoryReconciliationGate(
    async (payload) => processed.push(...payload.messages.map((item) => item.key.id)),
    { timeoutMs: 1000, logger: silentLogger }
  );
  gate.begin(7);
  assert(
    gate.hold({ type: "notify", messages: [{ key: { id: "USER_AFTER_RECONNECT", fromMe: false } }] }),
    "mensagem do colaborador aguarda a reconciliação do histórico"
  );
  assert(processed.length === 0, "pipeline não inicia antes da restauração do estado humano");
  await gate.release("history_complete");
  assert(
    processed.join(",") === "USER_AFTER_RECONNECT",
    "mensagem retida é liberada uma única vez após o histórico"
  );
  gate.stop();
}

function testBotEchoCanBeRecognizedAgainAfterHistorySync() {
  const tracker = new BotMessageTracker();
  const entry = tracker.begin("echo@s.whatsapp.net", "Resposta automática");
  tracker.confirm(entry, { key: { id: "BOT_ECHO" } });
  const echo = {
    key: { remoteJid: "echo@s.whatsapp.net", fromMe: true, id: "BOT_ECHO" },
    message: { conversation: "Resposta automática" },
  };
  assert(tracker.consumeIfBotMessage(echo), "eco automático ao vivo é reconhecido");
  assert(
    tracker.consumeIfBotMessage(echo),
    "mesmo eco repetido pelo histórico continua reconhecido como saída do bot"
  );
}

async function testPythonTimeoutAndQueue() {
  const tempDir = fs.mkdtempSync(path.join(os.tmpdir(), "bridge-stability-"));
  const script = path.join(tempDir, "child.js");
  fs.writeFileSync(
    script,
    "const delay=Number(process.argv[2]); setTimeout(()=>console.log('{\"text\":\"ok\"}'), delay);",
    "utf8"
  );
  try {
    const bridge = new PythonBridgeManager({
      pythonBin: process.execPath,
      script,
      maxConcurrent: 1,
      killGraceSeconds: 0.01,
      logger: silentLogger,
    });
    const first = bridge.run(["80"], 500, { userId: "one", operation: "test" });
    const second = bridge.run(["10"], 500, { userId: "two", operation: "test" });
    await wait(10);
    assert(
      bridge.getStats().active === 1 && bridge.getStats().queued === 1,
      "ponte Python limita concorrência e expõe fila"
    );
    await Promise.all([first, second]);
    assert(bridge.getStats().active === 0, "filhos Python concluídos são removidos do monitor");

    let timeoutError;
    try {
      await bridge.run(["5000"], 20, { userId: "timeout", operation: "test" });
    } catch (error) {
      timeoutError = error;
    }
    assert(timeoutError?.timedOut === true, "processo Python excedente é encerrado por timeout");
    assert(bridge.getStats().active === 0, "processo encerrado não permanece ativo");
  } finally {
    fs.rmSync(tempDir, { recursive: true, force: true });
  }
}

function testHealthRecovery() {
  let reconnects = 0;
  const monitor = new HealthMonitor({
    connection: {
      getStats: () => ({
        status: "disconnected",
        reconnectScheduled: false,
        connecting: false,
        listenerCounts: {},
      }),
      requestReconnect: () => { reconnects += 1; return true; },
      getSocket: () => null,
    },       
    messageBuffer: {
      getStats: () => ({ timerCount: 0 }),
      recoverStale: () => 1,
    },
    conversationManager: {
      getStats: () => ({ timerCount: 0 }),
      recoverStaleProcessing: () => 1,
      pruneInactiveNormal: () => 0,
    },
    pythonBridge: { getStats: () => ({ active: 0, queued: 0, timerCount: 0 }) },
    botMessageTracker: { getStats: () => ({}), pruneExpired: () => 0 },
    businessHours: { getStats: () => ({ timerCount: 0 }) },
  }, {
    enabled: true,
    logger: silentLogger,
  });
  const snapshot = monitor.tick();
  assert(reconnects === 1, "Health Monitor recupera conexão sem tentativa pendente");
  assert(
    snapshot.recoveries.includes("buffers_flushed:1")
    && snapshot.recoveries.includes("processing_states_reset:1"),
    "Health Monitor recupera buffer e estado de processamento presos"
  );
}

async function main() {
  await testHistoricalFromMe();
  await testSerializedBuffer();
  testBaileysAuthDirCanUseEnvironment();
  testAdminAccessControl();
  testAdminServerRequiresPort();
  testAdminServerBasePath();
  await testLocalSessionInvalidation();
  await testCentralBotConnectionCheck();
  await testReconnectAfterFailedAttempt();
  await testHeartbeatRecoversZombieSocket();
  await testConnection405RefreshesCachedVersion();
  await testHistoryReconciliationGate();
  testBotEchoCanBeRecognizedAgainAfterHistorySync();
  await testPythonTimeoutAndQueue();
  testHealthRecovery();
  console.log("\nTestes de estabilidade concluídos.");
}

main().catch((error) => {
  console.error(error.stack || error);
  process.exitCode = 1;
});
