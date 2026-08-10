const assert = require("assert");
const path = require("path");

const projectRoot = path.resolve(__dirname, "..", "..");
const ecosystem = require(path.join(projectRoot, "ecosystem.config.cjs"));

assert(Array.isArray(ecosystem.apps), "ecosystem deve declarar apps");
assert.strictEqual(ecosystem.apps.length, 1, "somente uma instância deve ser configurada");

const app = ecosystem.apps[0];
assert.strictEqual(app.name, "agente-beneficios");
assert.strictEqual(app.cwd, projectRoot);
assert.strictEqual(app.script, path.join("node", "bot.js"));
assert.strictEqual(
  app.interpreter,
  process.execPath,
  "PM2 deve usar explicitamente o mesmo executável Node que carregou a configuração"
);
assert.strictEqual(app.instances, 1);
assert.strictEqual(app.exec_mode, "fork");
assert.strictEqual(app.autorestart, true);
assert.strictEqual(app.watch, false);
assert(app.kill_timeout >= 10000, "encerramento deve permitir limpeza graciosa");
assert(app.max_memory_restart, "deve haver proteção contra crescimento de memória");
assert.strictEqual(
  app.env?.AGENTE_ENV,
  "production",
  "PM2 deve selecionar explicitamente o ambiente e a coleção de produção"
);

console.log("OK: configuração PM2 usa uma instância, autorestart e shutdown gracioso");
