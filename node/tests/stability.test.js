const { EventEmitter } = require("events");
const fs = require("fs");
const os = require("os");
const path = require("path");
const {
  BotMessageTracker,
  HistoryReconciliationGate,
  createMessagesUpsertHandler,
  isFreshManualMessage,
} = require("../bot");
const { ConversationManager, STATUS } = require("../conversation_manager");
const { WhatsAppConnectionManager } = require("../login_wpp");
const { MessageBuffer } = require("../message_buffer");
const { PythonBridgeManager } = require("../python_bridge");
const { HealthMonitor } = require("../health_monitor");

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
