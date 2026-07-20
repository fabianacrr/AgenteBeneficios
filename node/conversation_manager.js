/**
 * conversation_manager.js
 * ------------------------
 * Estados possíveis (definidos em config/settings.json -> conversation.states):
 *   NORMAL, BOT_RESPONDENDO, AGUARDANDO_ANALISTA, EM_ATENDIMENTO, FINALIZADO
 *
 * O estado "de verdade" (AGUARDANDO_ANALISTA após fallback, contexto de
 * categoria/intenção etc.) já é controlado pelo motor Python e persistido em
 * data/conversations/*.json — este módulo mantém apenas um espelho leve em
 * memória no lado Node, usado para:
 *   - marcar visualmente quando o bot está processando (BOT_RESPONDENDO),
 *     evitando reprocessar mensagens da mesma pessoa em paralelo;
 *   - decidir quando reenviar a mensagem de boas-vindas após inatividade.
 */
const config = require("./config");

const STATUS = Object.freeze({
  NORMAL: "NORMAL",
  BOT_RESPONDENDO: "BOT_RESPONDENDO",
  AGUARDANDO_ANALISTA: "AGUARDANDO_ANALISTA",
  EM_ATENDIMENTO: "EM_ATENDIMENTO",
  FINALIZADO: "FINALIZADO",
});

class ConversationManager {
  constructor() {
    /** @type {Map<string, { status: string, lastSeen: number }>} */
    this.sessions = new Map();
    this.inactivityMs = config.get("conversation.inactivity_reset_minutes", 30) * 60 * 1000;
  }

  _get(userId) {
    let session = this.sessions.get(userId);
    const now = Date.now();
    if (!session) {
      session = { status: STATUS.NORMAL, lastSeen: now };
      this.sessions.set(userId, session);
    } else if (now - session.lastSeen >= this.inactivityMs) {
      session.status = STATUS.NORMAL;
    }
    session.lastSeen = now;
    return session;
  }

  isBusy(userId) {
    const session = this._get(userId);
    return session.status === STATUS.BOT_RESPONDENDO;
  }

  markProcessing(userId) {
    this._get(userId).status = STATUS.BOT_RESPONDENDO;
  }

  markDone(userId, engineFallback) {
    const session = this._get(userId);
    session.status = engineFallback ? STATUS.AGUARDANDO_ANALISTA : STATUS.NORMAL;
  }
}

module.exports = { ConversationManager, STATUS };
