/**
 * Regra de expediente e fila persistente de mensagens recebidas à noite.
 * Este módulo não interpreta dúvidas nem chama o Python.
 */
const fs = require("fs");
const path = require("path");
const config = require("./config");
const { operationalLogger } = require("./operational_logger");

const WEEKDAY_NUMBERS = {
  Sun: 0,
  Mon: 1,
  Tue: 2,
  Wed: 3,
  Thu: 4,
  Fri: 5,
  Sat: 6,
};

function parseTime(value) {
  const match = /^(\d{2}):(\d{2})$/.exec(String(value || ""));
  if (!match) throw new Error(`Horário inválido: ${value}`);
  const hour = Number(match[1]);
  const minute = Number(match[2]);
  if (hour > 23 || minute > 59) throw new Error(`Horário inválido: ${value}`);
  return hour * 60 + minute;
}

class BusinessHoursService {
  constructor(options = {}) {
    this.enabled = options.enabled ?? config.get("business_hours.enabled", true);
    this.timezone = options.timezone || config.get("business_hours.timezone", "America/Recife");
    this.weekdays = new Set(options.weekdays || config.get("business_hours.weekdays", [1, 2, 3, 4, 5]));
    this.startMinute = parseTime(options.startTime || config.get("business_hours.start_time", "08:00"));
    this.endMinute = parseTime(options.endTime || config.get("business_hours.end_time", "18:00"));
    this.maxAgeMs = (options.pendingMaxAgeHours || config.get("business_hours.pending_max_age_hours", 24)) * 60 * 60 * 1000;
    this.checkMs = (options.queueCheckSeconds || config.get("business_hours.queue_check_seconds", 60)) * 1000;
    this.noticeMessage = options.noticeMessage || config.get("business_hours.notice_message", "");
    this.persistenceEnabled = options.persist !== false;
    this.persistenceFile = options.persistenceFile
      || config.resolvePath(config.get("paths.off_hours_queue_file", "data/off_hours_queue.json"));
    this.clock = options.clock || (() => new Date());
    this.entries = new Map();
    this.timer = null;
    this.processing = false;
    this._load();
  }

  localParts(date = this.clock()) {
    const formatter = new Intl.DateTimeFormat("en-US", {
      timeZone: this.timezone,
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      hourCycle: "h23",
      weekday: "short",
    });
    const parts = Object.fromEntries(
      formatter.formatToParts(date).filter((part) => part.type !== "literal").map((part) => [part.type, part.value])
    );
    return {
      year: Number(parts.year),
      month: Number(parts.month),
      day: Number(parts.day),
      hour: Number(parts.hour),
      minute: Number(parts.minute),
      weekday: WEEKDAY_NUMBERS[parts.weekday],
    };
  }

  isOpen(date = this.clock()) {
    if (!this.enabled) return true;
    const local = this.localParts(date);
    const minute = local.hour * 60 + local.minute;
    return this.weekdays.has(local.weekday)
      && minute >= this.startMinute
      && minute <= this.endMinute;
  }

  isRecent(date, now = this.clock()) {
    const age = now.getTime() - date.getTime();
    return age >= 0 && age <= this.maxAgeMs;
  }

  nextOpeningKey(date = this.clock()) {
    const local = this.localParts(date);
    const minute = local.hour * 60 + local.minute;
    const calendar = new Date(Date.UTC(local.year, local.month - 1, local.day));
    if (!(this.weekdays.has(local.weekday) && minute < this.startMinute)) {
      calendar.setUTCDate(calendar.getUTCDate() + 1);
    }
    while (!this.weekdays.has(calendar.getUTCDay())) {
      calendar.setUTCDate(calendar.getUTCDate() + 1);
    }
    return `open-${calendar.toISOString().slice(0, 10)}`;
  }

  recordUserMessage(userId, text, messageId, date = this.clock(), options = {}) {
    const now = date.getTime();
    const entry = this.entries.get(userId) || {
      userId,
      messages: [],
      lastSender: "user",
      lastActivityAt: now,
      noticeKey: null,
    };
    entry.messages.push({ text: String(text).trim(), messageId: messageId || null, receivedAt: now });
    entry.messages = entry.messages.filter((message) => now - message.receivedAt <= this.maxAgeMs).slice(-20);
    entry.lastSender = "user";
    entry.lastActivityAt = now;
    const openingKey = this.nextOpeningKey(date);
    const requestNotice = options.requestNotice !== false;
    const shouldNotify = requestNotice && entry.noticeKey !== openingKey;
    if (shouldNotify) entry.noticeKey = openingKey;
    this.entries.set(userId, entry);
    this._persist();
    return { shouldNotify, noticeMessage: this.noticeMessage };
  }

  allowNoticeRetry(userId) {
    const entry = this.entries.get(userId);
    if (!entry) return;
    entry.noticeKey = null;
    this._persist();
  }

  recordAnalystMessage(userId, date = this.clock()) {
    const entry = this.entries.get(userId);
    if (!entry) return;
    entry.lastSender = "analyst";
    entry.lastActivityAt = date.getTime();
    this._persist();
  }

  linkUserAliases(canonicalUserId, aliases = []) {
    const ids = [canonicalUserId, ...aliases].filter(Boolean);
    const existing = ids
      .map((id) => this.entries.get(id))
      .filter(Boolean);
    if (!existing.length) return;

    // A entrada mais recente define quem falou por último. Mensagens e a
    // chave do aviso já enviado são preservadas ao migrar número <-> LID.
    existing.sort((left, right) => (
      (right.lastActivityAt || 0) - (left.lastActivityAt || 0)
    ));
    const merged = {
      ...existing[0],
      userId: canonicalUserId,
      messages: [],
      noticeKey: existing.find((entry) => entry.noticeKey)?.noticeKey || null,
    };
    const seenMessages = new Set();
    for (const entry of existing) {
      for (const message of entry.messages || []) {
        const key = message.messageId
          || `${message.receivedAt || 0}|${message.text || ""}`;
        if (seenMessages.has(key)) continue;
        seenMessages.add(key);
        merged.messages.push(message);
      }
    }
    merged.messages.sort((left, right) => (
      (left.receivedAt || 0) - (right.receivedAt || 0)
    ));
    merged.messages = merged.messages.slice(-20);

    for (const id of ids) this.entries.delete(id);
    this.entries.set(canonicalUserId, merged);
    this._persist();
    operationalLogger.info("off_hours_aliases_merged", {
      canonicalUserId,
      aliases,
      messageCount: merged.messages.length,
      noticeAlreadySent: Boolean(merged.noticeKey),
    });
  }

  _takeEntry(userId, date = this.clock()) {
    const entry = this.entries.get(userId);
    if (!entry) return null;
    this.entries.delete(userId);
    this._persist();
    const recent = date.getTime() - entry.lastActivityAt <= this.maxAgeMs;
    if (!recent || entry.lastSender !== "user") return null;
    const recentMessages = entry.messages.filter(
      (message) => date.getTime() - message.receivedAt <= this.maxAgeMs
    );
    const text = recentMessages.map((message) => message.text).filter(Boolean).join("\n").trim();
    return text ? { ...entry, text } : null;
  }

  takePendingForUser(userId, date = this.clock()) {
    if (!this.isOpen(date)) return null;
    return this._takeEntry(userId, date);
  }

  async processPending(onPending, date = this.clock()) {
    if (!this.isOpen(date) || this.processing) return;
    this.processing = true;
    try {
      for (const userId of [...this.entries.keys()]) {
        const pending = this._takeEntry(userId, date);
        if (!pending) continue;
        try {
          await onPending(pending);
        } catch (error) {
          this.entries.set(userId, pending);
          this._persist();
          operationalLogger.error("off_hours_pending_failed", { userId, error });
        }
      }
    } finally {
      this.processing = false;
    }
  }

  start(onPending) {
    const run = () => this.processPending(onPending).catch((error) => {
      operationalLogger.error("off_hours_queue_check_failed", { error });
    });
    run();
    this.timer = setInterval(run, this.checkMs);
    this.timer.unref?.();
  }

  stop() {
    if (this.timer) clearInterval(this.timer);
    this.timer = null;
  }

  getStats() {
    return {
      pendingUsers: this.entries.size,
      processing: this.processing,
      timerCount: this.timer ? 1 : 0,
    };
  }

  _load() {
    if (!this.persistenceEnabled) return;
    try {
      if (!fs.existsSync(this.persistenceFile)) return;
      const data = JSON.parse(fs.readFileSync(this.persistenceFile, "utf8"));
      for (const entry of data.entries || []) this.entries.set(entry.userId, entry);
    } catch (error) {
      operationalLogger.error("off_hours_queue_load_failed", { error });
    }
  }

  _persist() {
    if (!this.persistenceEnabled) return;
    try {
      fs.mkdirSync(path.dirname(this.persistenceFile), { recursive: true });
      const temporaryFile = `${this.persistenceFile}.tmp`;
      fs.writeFileSync(temporaryFile, JSON.stringify({ entries: [...this.entries.values()] }, null, 2), "utf8");
      fs.renameSync(temporaryFile, this.persistenceFile);
    } catch (error) {
      operationalLogger.error("off_hours_queue_persist_failed", { error });
    }
  }
}

module.exports = { BusinessHoursService, parseTime };
