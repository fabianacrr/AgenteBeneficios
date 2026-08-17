const path = require("path");
const fs = require("fs");
const {
  default: makeWASocket,
  useMultiFileAuthState,
  fetchLatestBaileysVersion,
  DisconnectReason,
} = require("@whiskeysockets/baileys");
const qrcode = require("qrcode-terminal");
const pino = require("pino");
const config = require("./config");
const { operationalLogger } = require("./operational_logger");
const {
  BAILEYS_AUTH_DIR,
  DEFAULT_BAILEYS_AUTH_DIR,
  resolveBaileysAuthDir,
} = require("./auth_dir");

const AUTH_DIR = BAILEYS_AUTH_DIR;

class WhatsAppSessionExpiredError extends Error {
  constructor(message = "A sessão do WhatsApp expirou e requer um novo QR Code.", options = {}) {
    super(message, options);
    this.name = "WhatsAppSessionExpiredError";
    this.code = "WHATSAPP_SESSION_EXPIRED";
    this.statusCode = 403;
  }
}

function resolveSafeAuthDir(authDir) {
  if (typeof authDir !== "string" || !authDir.trim()) {
    throw new TypeError("O diretório de autenticação não pode ser vazio ou nulo.");
  }

  const requestedPath = authDir.trim();
  const resolvedPath = path.resolve(requestedPath);
  const filesystemRoot = path.parse(resolvedPath).root;
  const currentDirectory = path.resolve(".");

  if (
    requestedPath === "."
    || requestedPath === "./"
    || resolvedPath === filesystemRoot
    || resolvedPath === currentDirectory
    || resolvedPath === path.resolve(config.PROJECT_ROOT)
    || resolvedPath === path.resolve(config.PROJECT_ROOT, "node")
  ) {
    throw new Error(`Diretório de autenticação inseguro recusado: ${requestedPath}`);
  }

  return resolvedPath;
}

/**
 * Invalida exclusivamente os arquivos locais da sessão Baileys.
 * Não existe acesso a BigQuery ou a qualquer armazenamento em nuvem neste fluxo.
 */
async function invalidateSession(authDir, logger = operationalLogger) {
  try {
    const safeAuthDir = resolveSafeAuthDir(authDir);
    logger.info("whatsapp_session_invalidation_started", { authDir: safeAuthDir });

    if (!fs.existsSync(safeAuthDir)) {
      logger.info("whatsapp_session_invalidation_skipped", {
        authDir: safeAuthDir,
        reason: "directory_not_found",
      });
      return { removed: false, authDir: safeAuthDir };
    }

    fs.rmSync(safeAuthDir, { recursive: true, force: true });
    logger.warn("whatsapp_session_invalidation_succeeded", { authDir: safeAuthDir });
    return { removed: true, authDir: safeAuthDir };
  } catch (error) {
    logger.error("whatsapp_session_invalidation_failed", { authDir, error });
    throw error;
  }
}

function disconnectStatusCode(lastDisconnect) {
  const error = lastDisconnect?.error;
  return error?.output?.statusCode
    ?? error?.data?.statusCode
    ?? error?.statusCode
    ?? null;
}

function disconnectReasonName(statusCode) {
  return DisconnectReason[statusCode] || "unknown";
}

function promiseWithTimeout(promise, timeoutMs, label) {
  let timer;
  const timeout = new Promise((_, reject) => {
    timer = setTimeout(() => reject(new Error(`${label} após ${timeoutMs}ms.`)), timeoutMs);
    timer.unref?.();
  });
  return Promise.race([promise, timeout]).finally(() => clearTimeout(timer));
}

class WhatsAppConnectionManager {
  constructor(options = {}) {
    this.makeSocket = options.makeSocket || makeWASocket;
    this.loadAuth = options.loadAuth || useMultiFileAuthState;
    this.fetchVersion = options.fetchVersion || fetchLatestBaileysVersion;
    this.logger = options.logger || operationalLogger;
    this.authDir = options.authDir || AUTH_DIR;
    this.invalidateSession = options.invalidateSession
      || ((authDir) => invalidateSession(authDir, this.logger));
    this.removeAuth = options.removeAuth
      || (() => this.invalidateSession(this.authDir));
    this.initialDelayMs = (options.initialDelaySeconds
      || config.get("whatsapp.reconnect_initial_delay_seconds")) * 1000;
    this.maxDelayMs = (options.maxDelaySeconds
      || config.get("whatsapp.reconnect_max_delay_seconds")) * 1000;
    this.backoffFactor = options.backoffFactor
      || config.get("whatsapp.reconnect_backoff_factor");
    this.connectTimeoutMs = (options.connectTimeoutSeconds
      || config.get("whatsapp.connect_timeout_seconds")) * 1000;
    this.heartbeatTimeoutMs = (options.heartbeatTimeoutSeconds
      || config.get("whatsapp.heartbeat_timeout_seconds", 10)) * 1000;
    this.heartbeatFailureThreshold = options.heartbeatFailureThreshold
      || config.get("whatsapp.heartbeat_failure_threshold", 2);
    this.versionRefreshCooldownMs = (options.versionRefreshCooldownSeconds
      || config.get("whatsapp.version_refresh_cooldown_seconds", 300)) * 1000;
    this.socket = null;
    this.socketCleanup = null;
    this.latestQr = null;
    this.onSocket = null;
    this.status = "idle";
    this.generation = 0;
    this.reconnectAttempts = 0;
    this.reconnectTimer = null;
    this.connecting = null;
    this.lastConnectionUpdateAt = null;
    this.lastOpenAt = null;
    this.lastDisconnect = null;
    this.stopped = false;
    this.listenerCounts = {};
    this.listenerCountProvider = null;
    this.cachedVersion = null;
    this.lastVersionInvalidationAt = 0;
    this.heartbeatPromise = null;
    this.lastHeartbeatAt = null;
    this.lastHeartbeatOkAt = null;
    this.heartbeatFailures = 0;
  }

  async start(onSocket) {
    this.onSocket = onSocket;
    this.stopped = false;
    await this._connect();
    return this;
  }

  async _connect() {
    if (this.stopped || this.connecting) return this.connecting;
    if (this.reconnectTimer) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
    this.status = "connecting";
    this.lastConnectionUpdateAt = Date.now();
    this.connecting = this._createSocket()
      .catch((error) => {
        this.status = "disconnected";
        this.logger.error("whatsapp_connect_failed", {
          attempt: this.reconnectAttempts + 1,
          error,
        });
        this._scheduleReconnect("connect_failed");
      })
      .finally(() => {
        this.connecting = null;
      });
    return this.connecting;
  }

  async _createSocket() {
    const { state, saveCreds } = await this.loadAuth(this.authDir);
    if (!this.cachedVersion) {
      try {
        const versionResult = await this.fetchVersion();
        this.cachedVersion = versionResult?.version || null;
      } catch (error) {
        this.logger.warn("whatsapp_version_lookup_failed", { error });
      }
    }

    const socketOptions = {
      auth: state,
      logger: pino({ level: "silent" }),
      printQRInTerminal: false,
      connectTimeoutMs: this.connectTimeoutMs,
      syncFullHistory: config.get("whatsapp.sync_full_history", true) === true,
    };
    if (this.cachedVersion) socketOptions.version = this.cachedVersion;

    const sock = this.makeSocket(socketOptions);
    const generation = ++this.generation;
    this._disposeCurrentSocket(false);
    this.socket = sock;

    const credentialsHandler = () => Promise.resolve(saveCreds()).catch((error) => {
      this.logger.error("whatsapp_credentials_save_failed", { generation, error });
    });
    const connectionHandler = (update) => {
      Promise.resolve(this._handleConnectionUpdate(sock, generation, update)).catch((error) => {
        this.logger.error("whatsapp_connection_handler_failed", { generation, error });
        this.requestReconnect("connection_handler_failed");
      });
    };
    sock.ev.on("creds.update", credentialsHandler);
    sock.ev.on("connection.update", connectionHandler);

    let registration = null;
    try {
      registration = this.onSocket?.(sock, generation) || null;
    } catch (error) {
      sock.ev.off("creds.update", credentialsHandler);
      sock.ev.off("connection.update", connectionHandler);
      try {
        sock.end?.(error);
        sock.ev.removeAllListeners?.();
      } catch {
        // A falha original de registro é a informação relevante.
      }
      if (this.socket === sock) this.socket = null;
      throw error;
    }
    const applicationCleanup = typeof registration === "function"
      ? registration
      : registration?.cleanup;
    this.listenerCounts = registration?.listenerCounts || {};
    this.listenerCountProvider = registration?.getListenerCounts || null;
    this.socketCleanup = () => {
      applicationCleanup?.();
      sock.ev.off("creds.update", credentialsHandler);
      sock.ev.off("connection.update", connectionHandler);
    };

    this.logger.info("whatsapp_socket_created", {
      generation,
      reconnectAttempt: this.reconnectAttempts,
      listenerCounts: this.listenerCounts,
    });
  }

  async _handleConnectionUpdate(sock, generation, update) {
    if (generation !== this.generation || sock !== this.socket) return;
    const { connection, lastDisconnect, qr } = update;
    this.lastConnectionUpdateAt = Date.now();
    this.logger.info("whatsapp_connection_update", {
      generation,
      connection: connection || null,
      hasQr: Boolean(qr),
      statusCode: disconnectStatusCode(lastDisconnect),
    });

    if (qr) {
      this.status = "qr";
      this.latestQr = { value: qr, generatedAt: new Date().toISOString() };
      console.log("\n[WhatsApp] QR Code gerado. Abra Aparelhos conectados:");
      qrcode.generate(qr, { small: true });
      console.log(`[WhatsApp] Sessão será salva em: ${this.authDir}`);
    }

    if (connection === "connecting") this.status = "connecting";
    if (connection === "open") {
      this.status = "open";
      this.lastOpenAt = Date.now();
      this.lastHeartbeatOkAt = this.lastOpenAt;
      this.heartbeatFailures = 0;
      this.reconnectAttempts = 0;
      this.lastDisconnect = null;
      this.latestQr = null;
      this.logger.info("whatsapp_open", { generation });
      return;
    }

    if (connection !== "close") return;
    const statusCode = disconnectStatusCode(lastDisconnect);
    const reason = disconnectReasonName(statusCode);
    this.status = "closed";
    this.lastDisconnect = { statusCode, reason, at: Date.now() };
    this.logger.warn("whatsapp_closed", {
      generation,
      statusCode,
      reason,
      error: lastDisconnect?.error,
    });

    this._disposeCurrentSocket(false);
   
    const now = Date.now();
    if (
      statusCode === 405
      && now - this.lastVersionInvalidationAt >= this.versionRefreshCooldownMs
    ) {
      this.cachedVersion = null;
      this.lastVersionInvalidationAt = now;
      this.logger.warn("whatsapp_version_cache_invalidated", {
        generation,
        statusCode,
        cooldownMs: this.versionRefreshCooldownMs,
      });
    }
    if (statusCode === DisconnectReason.loggedOut || statusCode === 401) {
      try {
        await this.removeAuth();
        this.logger.warn("whatsapp_auth_removed", { reason });
      } catch (error) {
        this.logger.error("whatsapp_auth_remove_failed", { error });
      }
    }
    this._scheduleReconnect(reason);
  }

  _scheduleReconnect(reason) {
    if (this.stopped || this.reconnectTimer) return;
    const delay = Math.min(
      this.initialDelayMs * (this.backoffFactor ** this.reconnectAttempts),
      this.maxDelayMs
    );
    this.reconnectAttempts += 1;
    this.status = "reconnecting";
    this.logger.warn("whatsapp_reconnect_scheduled", {
      reason,
      attempt: this.reconnectAttempts,
      delayMs: delay,
    });
    this.reconnectTimer = setTimeout(() => {
      this.reconnectTimer = null;
      this._connect();
    }, delay);
  }

  requestReconnect(reason = "health_recovery") {
    if (this.stopped || this.status === "reconnecting" || this.connecting) return false;
    this.logger.warn("whatsapp_reconnect_requested", { reason, status: this.status });
    const oldSocket = this.socket;
    this._disposeCurrentSocket(false);
    try {
      oldSocket?.end?.(new Error(`Reconexão solicitada: ${reason}`));
    } catch (error) {
      this.logger.warn("whatsapp_socket_end_failed", { reason, error });
    }
    this._scheduleReconnect(reason);
    return true;
  }

  async resetSession(reason = "manual_qr_reset") {
    this.logger.warn("whatsapp_manual_session_reset_requested", { reason });
    await this.removeAuth();
    this.latestQr = null;
    const oldSocket = this.socket;
    this._disposeCurrentSocket(false);
    try {
      oldSocket?.end?.(new Error(`Sessão reiniciada manualmente: ${reason}`));
    } catch (error) {
      this.logger.warn("whatsapp_socket_end_failed", { reason, error });
    }
    this._scheduleReconnect(reason);
    return { ok: true, authDir: this.authDir };
  }

  getLatestQr() {
    return this.latestQr ? { ...this.latestQr } : null;
  }

  probeLiveness() {
    if (this.status !== "open" || !this.socket) {
      return Promise.resolve({ ok: false, skipped: true, reason: "socket_not_open" });
    }
    if (this.heartbeatPromise) return this.heartbeatPromise;

    const sock = this.socket;
    const generation = this.generation;
    this.lastHeartbeatAt = Date.now();
    this.heartbeatPromise = (async () => {
      try {
        if (typeof sock.query !== "function") {
          return { ok: true, skipped: true, reason: "query_not_supported" };
        }
        await promiseWithTimeout(
          sock.query({
            tag: "iq",
            attrs: { to: "s.whatsapp.net", type: "get", xmlns: "w:p" },
            content: [{ tag: "ping", attrs: {} }],
          }),
          this.heartbeatTimeoutMs,
          "Timeout do heartbeat do WhatsApp"
        );
        if (sock !== this.socket || generation !== this.generation) {
          return { ok: false, skipped: true, reason: "socket_replaced" };
        }
        this.lastHeartbeatOkAt = Date.now();
        this.heartbeatFailures = 0;
        this.logger.info("whatsapp_heartbeat_ok", { generation });
        return { ok: true };
      } catch (error) {
        if (sock !== this.socket || generation !== this.generation) {
          return { ok: false, skipped: true, reason: "socket_replaced" };
        }
        this.heartbeatFailures += 1;
        this.logger.warn("whatsapp_heartbeat_failed", {
          generation,
          failures: this.heartbeatFailures,
          threshold: this.heartbeatFailureThreshold,
          error,
        });
        let reconnectRequested = false;
        if (this.heartbeatFailures >= this.heartbeatFailureThreshold) {
          reconnectRequested = this.requestReconnect("heartbeat_failed");
        }
        return { ok: false, reconnectRequested, error };
      }
    })().finally(() => {
      this.heartbeatPromise = null;
    });
    return this.heartbeatPromise;
  }

  _disposeCurrentSocket(endSocket) {
    if (!this.socket) return;
    const oldSocket = this.socket;
    try {
      this.socketCleanup?.();
      if (endSocket) oldSocket.end?.(new Error("Socket substituído"));
      oldSocket.ev.removeAllListeners?.();
    } catch (error) {
      this.logger.warn("whatsapp_socket_cleanup_failed", { error });
    }
    this.socketCleanup = null;
    this.socket = null;
    this.listenerCounts = {};
    this.listenerCountProvider = null;
  }

  getSocket() {
    return this.socket;
  }

  /**
   * Valida a única conexão central do bot. O clientId é usado somente para
   * rastreabilidade; ele nunca cria uma sessão por colaborador.
   *
   * Este método deve ser chamado em uma verificação explícita de sessão, não
   * durante reconexões transitórias administradas pelo próprio Baileys.
   */
  async checkBotConnection(clientId = "central_bot") {
    try {
      const connectionId = this.socket?.user?.id;
      if (typeof connectionId === "string" && connectionId.trim()) {
        this.logger.info("whatsapp_session_check_succeeded", {
          clientId,
          connectionId,
        });
        return connectionId;
      }

      this.logger.warn("whatsapp_session_check_inactive", {
        clientId,
        status: this.status,
        authDir: this.authDir,
      });

      let cleanupError = null;
      try {
        await this.invalidateSession(this.authDir);
      } catch (error) {
        cleanupError = error;
      }

      this.cachedVersion = null;
      const sessionError = new WhatsAppSessionExpiredError(
        "A sessão do WhatsApp expirou. Gere e leia um novo QR Code para reconectar o bot.",
        cleanupError ? { cause: cleanupError } : undefined
      );
      if (cleanupError) sessionError.cleanupError = cleanupError;
      throw sessionError;
    } catch (error) {
      const logMethod = error instanceof WhatsAppSessionExpiredError ? "warn" : "error";
      this.logger[logMethod]("whatsapp_session_check_failed", {
        clientId,
        status: this.status,
        error,
      });
      throw error;
    }
  }

  getStats() {
    const listenerCounts = this.listenerCountProvider?.() || this.listenerCounts;
    return {
      status: this.status,
      generation: this.generation,
      reconnectAttempts: this.reconnectAttempts,
      reconnectScheduled: Boolean(this.reconnectTimer),
      hasQr: Boolean(this.latestQr),
      timerCount: this.reconnectTimer ? 1 : 0,
      connecting: Boolean(this.connecting),
      listenerCounts,
      lastConnectionUpdateAt: this.lastConnectionUpdateAt,
      lastOpenAt: this.lastOpenAt,
      lastDisconnect: this.lastDisconnect,
      lastHeartbeatAt: this.lastHeartbeatAt,
      lastHeartbeatOkAt: this.lastHeartbeatOkAt,
      heartbeatFailures: this.heartbeatFailures,
    };
  }

  stop() {
    this.stopped = true;
    if (this.reconnectTimer) clearTimeout(this.reconnectTimer);
    this.reconnectTimer = null;
    this._disposeCurrentSocket(true);
    this.heartbeatPromise = null;
    this.latestQr = null;
    this.status = "stopped";
  }
}

async function connectToWhatsApp(onSocket, options = {}) {
  const manager = new WhatsAppConnectionManager(options);
  await manager.start(onSocket);
  return manager;
}

module.exports = {
  AUTH_DIR,
  DEFAULT_BAILEYS_AUTH_DIR,
  WhatsAppSessionExpiredError,
  WhatsAppConnectionManager,
  connectToWhatsApp,
  disconnectReasonName,
  disconnectStatusCode,
  invalidateSession,
  resolveBaileysAuthDir,
  resolveSafeAuthDir,
};
