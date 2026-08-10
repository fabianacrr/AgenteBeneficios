/**
 * config.js
 * ---------
 * Carrega config/settings.json (o MESMO arquivo usado pelo lado Python),
 * garantindo uma única fonte de verdade para configuração em todo o
 * projeto. Nenhum valor fixo (tempos, mensagens, caminhos) deve ficar
 * hardcoded em nenhum arquivo .js — tudo vem daqui.
 */
const fs = require("fs");
const path = require("path");

const PROJECT_ROOT = path.resolve(__dirname, "..");
const SETTINGS_PATH = path.join(PROJECT_ROOT, "config", "settings.json");

function loadSettings() {
  const raw = fs.readFileSync(SETTINGS_PATH, "utf-8");
  return JSON.parse(raw);
}

let _settings = null;

function getSettings() {
  if (_settings === null) {
    _settings = loadSettings();
  }
  return _settings;
}                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                   

function get(dottedKey, defaultValue = undefined) {
  const settings = getSettings();
  const parts = dottedKey.split(".");
  let node = settings;
  for (const part of parts) {
    if (node === undefined || node === null || !(part in node)) {
      return defaultValue;
    }
    node = node[part];
  }
  return node;
}

function resolvePath(relativePath) {
  return path.join(PROJECT_ROOT, relativePath);
}

module.exports = { getSettings, get, resolvePath, PROJECT_ROOT };
