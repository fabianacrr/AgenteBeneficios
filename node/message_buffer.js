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
const { operationalLogger } = require("./operational_logger");

class MessageBuffer {
  /**
   * @param {(userId: string, joinedText: string) => Promise<void>} onFlush
   *   Callback chamado quando o buffer de um usuário deve ser processado.
   */
  constructor(onFlush, options = {}) {
    this.onFlush = onFlush;
    this.waitMs = (config.get("message_buffer.wait_seconds", 6)) * 1000;
    this.maxMessages = config.get("message_buffer.max_messages_per_buffer", 8);
    this.staleMs = config.get("message_buffer.stale_after_seconds") * 1000;
    this.clock = options.clock || (() => Date.now());
    this.logger = options.logger || operationalLogger;
    /** @type {Map<string, { messages: string[], timer: NodeJS.Timeout, startedAt: number }>} */
    this.buffers = new Map();
    this.chains = new Map();
    this.activeFlushes = new Set();
    this.queuedFlushes = 0;
  }

  push(userId, text) {
    const clean = (text || "").trim();
    if (!clean) return;

    let entry = this.buffers.get(userId);
    if (!entry) {
      entry = { messages: [], timer: null, startedAt: this.clock() };
      this.buffers.set(userId, entry);
      this.logger.info("buffer_started", { userId });
    }

    entry.messages.push(clean);

    if (entry.timer) {
      clearTimeout(entry.timer);
    }

    const shouldFlushImmediately = entry.messages.length >= this.maxMessages;
    const delay = shouldFlushImmediately ? 0 : this.waitMs;

    entry.timer = setTimeout(() => {
      entry.timer = null;
      this._flush(userId);
    }, delay);
  }

  async _flush(userId) {
    const entry = this.buffers.get(userId);
    if (!entry) return;

    // Se já existe uma resposta sendo calculada para este usuário, a janela
    // que acabou de vencer pertence à mesma conversa. Mantemos o conteúdo
    // visível para takePending(), em vez de criar uma segunda execução na
    // cadeia. Sem esta proteção, o timer podia retirar a mensagem do Map
    // milissegundos antes de o pipeline procurar complementos tardios.
    if (this.activeFlushes.has(userId)) {
      entry.timer = null;
      this.logger.info("buffer_flush_deferred_during_processing", {
        userId,
        messageCount: entry.messages.length,
        waitMs: this.clock() - entry.startedAt,
      });
      return;
    }

    this.buffers.delete(userId);
    // Preserva os limites naturais das mensagens. A classificação só ocorre
    // depois deste flush, no Python; o buffer não tenta interpretar saudações.
    const joined = entry.messages.join("\n").trim();

    if (!joined) return;
    const previous = this.chains.get(userId) || Promise.resolve();
    this.queuedFlushes += 1;
    const queuedAt = this.clock();
    const current = previous
      .catch(() => {})
      .then(async () => {
        this.queuedFlushes -= 1;
        this.activeFlushes.add(userId);
        const startedAt = this.clock();
        this.logger.info("buffer_finished", {
          userId,
          messageCount: entry.messages.length,
          waitMs: startedAt - entry.startedAt,
          queueWaitMs: startedAt - queuedAt,
        });
        try {
          await this.onFlush(userId, joined);
        } catch (error) {
          this.logger.error("buffer_processing_error", { userId, error });
        } finally {
          this.activeFlushes.delete(userId);
          // Se o callback terminou sem consumir um buffer cujo timer venceu
          // durante o processamento (por erro ou limite de merges), ele não
          // pode ficar órfão. Nesse caso, inicia uma nova rodada normalmente.
          const pending = this.buffers.get(userId);
          if (pending && pending.timer === null) {
            this._flush(userId);
          }
        }
      })
      .finally(() => {
        if (this.chains.get(userId) === current) this.chains.delete(userId);
      });
    this.chains.set(userId, current);
    return current;
  }

  /** Força o flush imediato (útil em testes). */
  flushNow(userId) {
    const entry = this.buffers.get(userId);
    if (entry && entry.timer) clearTimeout(entry.timer);
    return this._flush(userId);
  }

  /**
   * Retira mensagens que chegaram enquanto o callback anterior ainda estava
   * processando. O chamador pode juntá-las à pergunta original e recalcular
   * a resposta antes de qualquer envio ao WhatsApp.
   */
  takePending(userId) {
    const entry = this.buffers.get(userId);
    if (!entry) return "";
    if (entry.timer) clearTimeout(entry.timer);
    this.buffers.delete(userId);
    const joined = entry.messages.join("\n").trim();
    if (joined) {
      this.logger.info("buffer_merged_during_processing", {
        userId,
        messageCount: entry.messages.length,
        waitMs: this.clock() - entry.startedAt,
      });
    }
    return joined;
  }

  recoverStale() {
    const now = this.clock();
    let recovered = 0;
    for (const [userId, entry] of this.buffers) {
      if (now - entry.startedAt < this.staleMs) continue;
      if (entry.timer) clearTimeout(entry.timer);
      entry.timer = null;
      this._flush(userId);
      recovered += 1;
    }
    return recovered;
  }

  getStats() {
    let pendingMessages = 0;
    let oldestStartedAt = null;
    for (const entry of this.buffers.values()) {
      pendingMessages += entry.messages.length;
      oldestStartedAt = oldestStartedAt === null
        ? entry.startedAt
        : Math.min(oldestStartedAt, entry.startedAt);
    }
    return {
      pendingBuffers: this.buffers.size,
      pendingMessages,
      activeFlushes: this.activeFlushes.size,
      queuedFlushes: this.queuedFlushes,
      timerCount: [...this.buffers.values()].filter((entry) => entry.timer).length,
      oldestAgeMs: oldestStartedAt === null ? 0 : this.clock() - oldestStartedAt,
    };
  }

  stop() {
    for (const entry of this.buffers.values()) {
      if (entry.timer) clearTimeout(entry.timer);
    }
    this.buffers.clear();
  }
}

module.exports = { MessageBuffer };
