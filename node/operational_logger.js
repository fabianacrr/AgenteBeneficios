const fs = require("fs");
const path = require("path");
const config = require("./config");
const { correlationRegistry } = require("./correlation_context");

function serializeError(error) {
  if (!error) return undefined;
  return {
    name: error.name,
    message: error.message || String(error),
    stack: error.stack,
    code: error.code,
  };
}

class OperationalLogger {
  constructor(options = {}) {
    this.file = options.file
      || config.resolvePath(config.get("paths.node_operational_log_file"));
    this.writeEnabled = options.write !== false;
    this.clock = options.clock || (() => new Date());
    if (this.writeEnabled) fs.mkdirSync(path.dirname(this.file), { recursive: true });
  }

  log(level, event, details = {}) {
    const correlationId = details.correlationId
      || (details.userId ? correlationRegistry.get(details.userId) : null);
    const record = {
      timestamp: this.clock().toISOString(),
      level,
      event,
      ...(correlationId ? { correlationId } : {}),
      ...details,
    };
    if (details.error instanceof Error) record.error = serializeError(details.error);
    const line = JSON.stringify(record);
    const output = level === "error" ? console.error : level === "warn" ? console.warn : console.log;
    output(`[${event}]`, details.message || "", details.error instanceof Error ? details.error.stack : "");
    if (this.writeEnabled) {
      fs.appendFile(this.file, `${line}\n`, (error) => {
        if (error) console.error("[OperationalLogger] Falha ao gravar log:", error.stack || error);
      });
    }
    return record;
  }

  info(event, details) { return this.log("info", event, details); }
  warn(event, details) { return this.log("warn", event, details); }
  error(event, details) { return this.log("error", event, details); }
}

const operationalLogger = new OperationalLogger();

module.exports = { OperationalLogger, operationalLogger, serializeError };
