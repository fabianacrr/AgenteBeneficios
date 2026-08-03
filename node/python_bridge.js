const { execFile } = require("child_process");
const fs = require("fs");
const path = require("path");
const config = require("./config");
const { operationalLogger } = require("./operational_logger");

const LOCAL_PYTHON = process.platform === "win32"
  ? path.join(config.PROJECT_ROOT, ".venv", "Scripts", "python.exe")
  : path.join(config.PROJECT_ROOT, ".venv", "bin", "python");
const PYTHON_BIN = process.env.PYTHON_BIN
  || (fs.existsSync(LOCAL_PYTHON) ? LOCAL_PYTHON : "python3");
const CLI_SCRIPT = path.join(config.PROJECT_ROOT, "python", "cli_respond.py");

class PythonBridgeManager {
  constructor(options = {}) {
    this.pythonBin = options.pythonBin || PYTHON_BIN;
    this.script = options.script || CLI_SCRIPT;
    this.maxConcurrent = options.maxConcurrent
      || config.get("python_bridge.max_concurrent_processes");
    this.maxOutputBytes = options.maxOutputBytes || config.get("python_bridge.max_output_bytes");
    this.killGraceMs = (options.killGraceSeconds
      || config.get("python_bridge.kill_grace_seconds")) * 1000;
    this.logger = options.logger || operationalLogger;
    this.active = new Map();
    this.queue = [];
    this.sequence = 0;
  }

  run(args, timeoutMs, metadata = {}) {
    return new Promise((resolve, reject) => {
      this.queue.push({ args, timeoutMs, metadata, resolve, reject });
      this._drain();
    });
  }

  _drain() {
    while (this.active.size < this.maxConcurrent && this.queue.length) {
      this._start(this.queue.shift());
    }
  }

  _start(task) {
    const id = ++this.sequence;
    const startedAt = Date.now();
    let timedOut = false;
    let forceKillTimer = null;
    this.logger.info("python_started", {
      processId: id,
      userId: task.metadata.userId,
      operation: task.metadata.operation,
      correlationId: task.metadata.correlationId,
      activeProcesses: this.active.size + 1,
      queuedProcesses: this.queue.length,
    });

    const child = execFile(
      this.pythonBin,
      [this.script, ...task.args],
      {
        cwd: config.PROJECT_ROOT,
        maxBuffer: this.maxOutputBytes,
        env: {
          ...process.env,
          ...(task.metadata.correlationId
            ? { AGENTE_CORRELATION_ID: task.metadata.correlationId }
            : {}),
        },
      },
      (error, stdout, stderr) => {
        clearTimeout(timeoutTimer);
        if (forceKillTimer) clearTimeout(forceKillTimer);
        this.active.delete(id);
        const durationMs = Date.now() - startedAt;
        this.logger.info("python_finished", {
          processId: id,
          pid: child.pid,
          userId: task.metadata.userId,
          operation: task.metadata.operation,
          correlationId: task.metadata.correlationId,
          durationMs,
          timedOut,
          exitError: error?.message,
          stderr: stderr?.trim() || undefined,
          activeProcesses: this.active.size,
          queuedProcesses: this.queue.length,
        });
        this._drain();
        if (error) {
          error.timedOut = timedOut;
          error.stderr = stderr;
          task.reject(error);
        } else {
          task.resolve({ stdout, stderr, durationMs });
        }
      }
    );

    this.active.set(id, {
      id,
      child,
      pid: child.pid,
      startedAt,
      userId: task.metadata.userId,
      operation: task.metadata.operation,
      correlationId: task.metadata.correlationId,
    });

    child.on("error", (error) => {
      this.logger.error("python_child_error", {
        processId: id,
        pid: child.pid,
        userId: task.metadata.userId,
        error,
      });
    });

    const timeoutTimer = setTimeout(() => {
      timedOut = true;
      this.logger.warn("python_timeout", {
        processId: id,
        pid: child.pid,
        userId: task.metadata.userId,
        timeoutMs: task.timeoutMs,
      });
      child.kill("SIGTERM");
      forceKillTimer = setTimeout(() => {
        if (!this.active.has(id)) return;
        this.logger.error("python_force_kill", {
          processId: id,
          pid: child.pid,
          userId: task.metadata.userId,
        });
        child.kill("SIGKILL");
      }, this.killGraceMs);
      forceKillTimer.unref?.();
    }, task.timeoutMs);
    timeoutTimer.unref?.();
  }

  getStats() {
    const now = Date.now();
    return {
      active: this.active.size,
      queued: this.queue.length,
      timerCount: this.active.size,
      processes: [...this.active.values()].map((item) => ({
        pid: item.pid,
        userId: item.userId,
        operation: item.operation,
        ageMs: now - item.startedAt,
      })),
    };
  }
}

const pythonBridgeManager = new PythonBridgeManager();

function safeFallback() {
  return {
    text: "Estou com uma instabilidade momentânea. Sua mensagem foi registrada e a Equipe de Benefícios irá te responder em breve.",
    matched: false,
    confidence: 0,
    fallback: true,
    urgent: false,
  };
}

async function askEngine(userId, message, metadata = {}) {
  const timeoutMs = config.get("python_bridge.timeout_seconds") * 1000;
  try {
    const { stdout } = await pythonBridgeManager.run(
      [userId, message],
      timeoutMs,
      { userId, operation: "answer", correlationId: metadata.correlationId }
    );
    const parsed = JSON.parse(stdout.trim());
    if (!parsed || typeof parsed.text !== "string") {
      throw new Error("Resposta Python sem campo text válido.");
    }
    return parsed;
  } catch (error) {
    operationalLogger.error("python_bridge_failed", { userId, error });
    return safeFallback();
  }
}

async function resetEngineConversation(userId) {
  const timeoutMs = config.get("python_bridge.reset_timeout_seconds") * 1000;
  const { stdout } = await pythonBridgeManager.run(
    ["--reset-conversation", userId],
    timeoutMs,
    { userId, operation: "reset" }
  );
  const result = JSON.parse(stdout.trim());
  if (!result.reset) throw new Error(result.error || "Falha ao reiniciar conversa.");
  return result;
}

module.exports = {
  PythonBridgeManager,
  askEngine,
  pythonBridgeManager,
  resetEngineConversation,
  safeFallback,
};
