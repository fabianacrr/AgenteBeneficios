const { randomUUID } = require("crypto");

class CorrelationRegistry {
  constructor() {
    this.entries = new Map();
  }

  begin(userId, messageId = null) {
    const existing = this.entries.get(userId);
    if (existing) {
      if (messageId) existing.messageIds.add(messageId);
      existing.updatedAt = Date.now();
      return existing.correlationId;
    }
    const entry = {
      correlationId: randomUUID(),
      messageIds: new Set(messageId ? [messageId] : []),
      startedAt: Date.now(),
      updatedAt: Date.now(),
    };
    this.entries.set(userId, entry);
    return entry.correlationId;
  }

  get(userId) {
    return this.entries.get(userId)?.correlationId || null;
  }

  complete(userId) {
    const correlationId = this.get(userId);
    this.entries.delete(userId);
    return correlationId;
  }

  getStats() {
    return { activeCorrelations: this.entries.size };
  }
}

const correlationRegistry = new CorrelationRegistry();

module.exports = { CorrelationRegistry, correlationRegistry };

