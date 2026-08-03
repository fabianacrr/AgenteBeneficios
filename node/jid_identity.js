const fs = require("fs");
const path = require("path");
const config = require("./config");
const { operationalLogger } = require("./operational_logger");

class JidIdentityResolver {
  constructor(options = {}) {
    this.persistenceFile = options.persistenceFile
      || config.resolvePath(config.get("paths.jid_aliases_file"));
    this.persist = options.persist !== false;
    this.onLinked = options.onLinked || (() => {});
    this.aliases = new Map();
    this._load();
  }

  _load() {
    if (!this.persist) return;
    try {
      if (!fs.existsSync(this.persistenceFile)) return;
      const data = JSON.parse(fs.readFileSync(this.persistenceFile, "utf8"));
      for (const item of data.mappings || []) {
        if (item.lid && item.jid) this._register(item.lid, item.jid, false);
      }
    } catch (error) {
      operationalLogger.error("jid_aliases_load_failed", { error });
    }
  }

  _save() {
    if (!this.persist) return;
    try {
      const mappings = [];
      const seen = new Set();
      for (const [alias, canonical] of this.aliases) {
        if (!canonical.endsWith("@lid") || !alias.endsWith("@s.whatsapp.net")) continue;
        const key = `${canonical}|${alias}`;
        if (seen.has(key)) continue;
        seen.add(key);
        mappings.push({ lid: canonical, jid: alias });
      }
      fs.mkdirSync(path.dirname(this.persistenceFile), { recursive: true });
      const temporary = `${this.persistenceFile}.tmp`;
      fs.writeFileSync(temporary, JSON.stringify({ mappings }, null, 2), "utf8");
      fs.renameSync(temporary, this.persistenceFile);
    } catch (error) {
      operationalLogger.error("jid_aliases_save_failed", { error });
    }
  }

  _register(lid, jid, save = true) {
    const cleanLid = String(lid || "").trim();
    const cleanJid = String(jid || "").trim();
    if (!cleanLid.endsWith("@lid") || !cleanJid.endsWith("@s.whatsapp.net")) return null;
    this.aliases.set(cleanLid, cleanLid);
    this.aliases.set(cleanJid, cleanLid);
    if (save) this._save();
    this.onLinked(cleanLid, [cleanJid]);
    return cleanLid;
  }

  register(lid, jid) {
    const canonical = this._register(lid, jid);
    if (canonical) {
      operationalLogger.info("jid_alias_linked", { canonical, lid, jid });
    }
    return canonical;
  }

  ingestContacts(contacts = []) {
    for (const contact of contacts || []) {
      this.register(contact?.lid, contact?.jid);
    }
  }

  resolve(rawJid) {
    const clean = String(rawJid || "").trim();
    return this.aliases.get(clean) || clean;
  }

  resolveMessage(msg) {
    const primary = msg?.key?.remoteJid || "";
    const alternative = msg?.key?.remoteJidAlt || msg?.key?.participantAlt || "";
    if (primary.endsWith("@lid") && alternative.endsWith("@s.whatsapp.net")) {
      this.register(primary, alternative);
    } else if (
      alternative.endsWith("@lid")
      && primary.endsWith("@s.whatsapp.net")
    ) {
      this.register(alternative, primary);
    }
    return this.resolve(primary);
  }
}

module.exports = { JidIdentityResolver };
