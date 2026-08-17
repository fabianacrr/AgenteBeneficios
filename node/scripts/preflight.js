const fs = require("fs");
const path = require("path");
const { spawnSync } = require("child_process");
const config = require("../config");
const { BAILEYS_AUTH_DIR } = require("../auth_dir");

const localPython = process.platform === "win32"
  ? path.join(config.PROJECT_ROOT, ".venv", "Scripts", "python.exe")
  : path.join(config.PROJECT_ROOT, ".venv", "bin", "python");
const python = process.env.PYTHON_BIN || (fs.existsSync(localPython) ? localPython : "python3");
const authDir = BAILEYS_AUTH_DIR;
let baileysInstalled = false;
try {
  require.resolve("@whiskeysockets/baileys");
  baileysInstalled = true;
} catch (_error) {
  baileysInstalled = false;
}
const pythonResult = spawnSync(
  python,
  [path.join(config.PROJECT_ROOT, "python", "diagnostics.py")],
  { cwd: config.PROJECT_ROOT, encoding: "utf8" }
);

const report = {
  ok: pythonResult.status === 0,
  node: process.version,
  environment: process.env.AGENTE_ENV || config.get("app.env", "development"),
  baileys: { dependencyInstalled: baileysInstalled },
  whatsapp: {
    authDir,
    authSessionPresent: fs.existsSync(authDir),
    liveConnection: "validated only when bot starts",
  },
  python: pythonResult.stdout ? JSON.parse(pythonResult.stdout) : {
    ok: false,
    error: pythonResult.stderr,
  },
};
report.ok = report.ok && baileysInstalled;
console.log(JSON.stringify(report, null, 2));
process.exitCode = report.ok ? 0 : 1;
