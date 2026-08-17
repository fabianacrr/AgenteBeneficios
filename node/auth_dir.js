const path = require("path");
const config = require("./config");

const DEFAULT_BAILEYS_AUTH_DIR = path.join(
  config.PROJECT_ROOT,
  "node",
  "auth_info_baileys"
);

function resolveBaileysAuthDir(value = process.env.BAILEYS_AUTH_DIR) {
  const configuredPath = typeof value === "string" ? value.trim() : "";
  return path.resolve(configuredPath || DEFAULT_BAILEYS_AUTH_DIR);
}

module.exports = {
  BAILEYS_AUTH_DIR: resolveBaileysAuthDir(),
  DEFAULT_BAILEYS_AUTH_DIR,
  resolveBaileysAuthDir,
};
