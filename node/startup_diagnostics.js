const { execFile } = require("child_process");
const fs = require("fs");
const path = require("path");
const config = require("./config");

function runStartupDiagnostics() {
  if (config.get("startup_diagnostics.enabled", true) !== true) {
    return Promise.resolve({ ok: true, skipped: true });
  }
  const localPython = process.platform === "win32"
    ? path.join(config.PROJECT_ROOT, ".venv", "Scripts", "python.exe")
    : path.join(config.PROJECT_ROOT, ".venv", "bin", "python");
  const python = process.env.PYTHON_BIN || (fs.existsSync(localPython) ? localPython : "python3");
  const script = path.join(config.PROJECT_ROOT, "python", "diagnostics.py");
  return new Promise((resolve) => {
    execFile(python, [script], {
      cwd: config.PROJECT_ROOT,
      timeout: 15000,
      maxBuffer: 1024 * 1024,
    }, (error, stdout, stderr) => {
      try {
        const report = JSON.parse(String(stdout || "").trim());
        resolve({ ...report, processError: error?.message, stderr: stderr?.trim() || undefined });
      } catch (parseError) {
        resolve({
          ok: false,
          error: error?.message || parseError.message,
          stderr: stderr?.trim() || undefined,
        });
      }
    });
  });
}

module.exports = { runStartupDiagnostics };

