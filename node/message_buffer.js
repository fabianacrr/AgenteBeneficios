/**
 * message_buffer.js
 * ------------------
 * Usuários do WhatsApp normalmente quebram uma única ideia em várias
 * mensagens curtas seguidas ("Oi" / "Meu ticket" / "Não caiu" / "Esse mês").
 * Este módulo junta mensagens consecutivas do mesmo usuário, aguardando um
 * tempo configurável de silêncio antes de considerar a "pergunta" completa
 * e disparar o callback de processamento.
 *
 * O tempo de espera e o número máximo de mensagens por buffer são lidos de
 * config/settings.json (message_buffer.wait_seconds /
 * message_buffer.max_messages_per_buffer) — nunca hardcoded aqui.
 */
const config = require("./config");

class MessageBuffer {
  /**
   * @param {(userId: string, joinedText: string) => Promise<void>} onFlush
   *   Callback chamado quando o buffer de um usuário deve ser processado.
   */
  constructor(onFlush) {
    this.onFlush = onFlush;
    this.waitMs = (config.get("message_buffer.wait_seconds", 6)) * 1000;
    this.maxMessages = config.get("message_buffer.max_messages_per_buffer", 8);
    /** @type {Map<string, { messages: string[], timer: NodeJS.Timeout }>} */
    this.buffers = new Map();
  }

  push(userId, text) {
    const clean = (text || "").trim();
    if (!clean) return;

    let entry = this.buffers.get(userId);
    if (!entry) {
      entry = { messages: [], timer: null };
      this.buffers.set(userId, entry);
    }

    entry.messages.push(clean);

    if (entry.timer) {
      clearTimeout(entry.timer);
    }

    const shouldFlushImmediately = entry.messages.length >= this.maxMessages;
    const delay = shouldFlushImmediately ? 0 : this.waitMs;

    entry.timer = setTimeout(() => this._flush(userId), delay);
  }

  async _flush(userId) {
    const entry = this.buffers.get(userId);
    if (!entry) return;

    this.buffers.delete(userId);
    const joined = entry.messages.join(". ").replace(/\.\s*\./g, ".").trim();

    try {
      await this.onFlush(userId, joined);
    } catch (err) {
      console.error(`[MessageBuffer] Erro ao processar buffer de ${userId}:`, err);
    }
  }

  /** Força o flush imediato (útil em testes). */
  flushNow(userId) {
    const entry = this.buffers.get(userId);
    if (entry && entry.timer) clearTimeout(entry.timer);
    return this._flush(userId);
  }
}

module.exports = { MessageBuffer };
