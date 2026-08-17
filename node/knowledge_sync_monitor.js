const { execFile } = require("child_process");
const fs = require("fs");
const path = require("path");
const config = require("./config");
const { operationalLogger } = require("./operational_logger");

const LOCAL_PYTHON = process.platform === "win32"
  ? path.join(config.PROJECT_ROOT, ".venv", "Scripts", "python.exe")
  : path.join(config.PROJECT_ROOT, ".venv", "bin", "python");

class KnowledgeSyncMonitor {
  constructor(options = {}) {
    this.enabled = options.enabled ?? config.get("google_sheets.enabled", false);
    this.intervalMs = options.intervalMs
      ?? Number(config.get("google_sheets.poll_interval_seconds", 300)) * 1000;
    this.timeoutMs = options.timeoutMs
      ?? Number(config.get("google_sheets.process_timeout_seconds", 60)) * 1000;
    this.python = options.python || process.env.PYTHON_BIN
      || (fs.existsSync(LOCAL_PYTHON) ? LOCAL_PYTHON : "python3");
    this.script = options.script
      || path.join(config.PROJECT_ROOT, "python", "google_sheets_sync.py");
    this.runner = options.runner || this._runProcess.bind(this);
    this.logger = options.logger || operationalLogger;
    this.running = false;
    this.timer = null;
  }

  _runProcess() {
    return new Promise((resolve, reject) => {
      execFile(this.python, [this.script], {
        cwd: config.PROJECT_ROOT,
        timeout: this.timeoutMs,
        maxBuffer: 1024 * 1024,
        env: { ...process.env },
      }, (error, stdout, stderr) => {
        if (error) {
          error.stderr = String(stderr || "").trim();
          reject(error);
          return;
        }
        try {
          resolve(JSON.parse(String(stdout || "").trim()));
        } catch (parseError) {
          parseError.stdout = stdout;
          reject(parseError);
        }
      });
    });
  }

  async checkNow() {
    if (!this.enabled) return { ok: true, status: "disabled" };
    if (this.running) return { ok: true, status: "already_running" };
    this.running = true;
    this.logger.info("knowledge_sync_check_started", {});
    try {
      const result = await this.runner();
      const level = result.ok === false ? "warn" : "info";
      this.logger[level]("knowledge_sync_check_finished", result);
      return result;
    } catch (error) {
      this.logger.error("knowledge_sync_process_failed", { error });
      return { ok: false, status: "process_failed", error: error.message };
    } finally {
      this.running = false;
    }
  }

  start() {
    if (!this.enabled || this.timer) return;
    this.timer = setInterval(() => {
      this.checkNow().catch((error) => {
        this.logger.error("knowledge_sync_unhandled_error", { error });
      });
    }, this.intervalMs);
    this.timer.unref?.();
  }

  stop() {
    if (this.timer) clearInterval(this.timer);
    this.timer = null;
  }

  getStats() {
    return { enabled: this.enabled, running: this.running, timerActive: Boolean(this.timer) };
  }
}

module.exports = { KnowledgeSyncMonitor };
