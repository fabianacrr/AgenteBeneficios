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
 *   - pausar um JID após fallback ou intervenção humana;
 *   - expirar a pausa após o período configurado sem interação;
 *   - finalizar o atendimento humano a partir da última resposta do analista.
 */
const config = require("./config");
const fs = require("fs");
const path = require("path");
const { operationalLogger } = require("./operational_logger");

const STATUS = Object.freeze({
  NORMAL: "NORMAL",
  BOT_RESPONDENDO: "BOT_RESPONDENDO",
  AGUARDANDO_ANALISTA: "AGUARDANDO_ANALISTA",
  EM_ATENDIMENTO: "EM_ATENDIMENTO",
  FINALIZADO: "FINALIZADO",
});

class ConversationManager {
  constructor(options = {}) {
    /** @type {Map<string, {
     *   status: string,
     *   lastSeen: number,
     *   pauseReason: string | null,
     *   lastUserMessageId: string | null,
     *   lastAnalystMessageAt: number | null,
     *   closeCandidateAt: number | null
     * }>} */
    this.sessions = new Map();
    this.inactivityMs = config.get("conversation.inactivity_reset_minutes", 240) * 60 * 1000;
    this.pauseMs = config.get("human_handoff.pause_hours", 24) * 60 * 60 * 1000;
    this.autoFinalizeMs = config.get("human_attendance.auto_finalize_after_minutes") * 60 * 1000;
    this.acknowledgementFinalizeMs = (
      config.get("human_attendance.acknowledgement_finalize_after_minutes") * 60 * 1000
    );
    if (!Number.isFinite(this.autoFinalizeMs) || this.autoFinalizeMs <= 0) {
      throw new Error("Configuração human_attendance.auto_finalize_after_minutes inválida.");
    }
    if (!Number.isFinite(this.acknowledgementFinalizeMs) || this.acknowledgementFinalizeMs <= 0) {
      throw new Error(
        "Configuração human_attendance.acknowledgement_finalize_after_minutes inválida."
      );
    }
    this.clock = options.clock || (() => Date.now());
    this.onAutoFinalize = options.onAutoFinalize || (async () => {});
    this.scheduleTimers = options.scheduleTimers !== false;
    this.finalizeTimers = new Map();
    this.persistenceEnabled = options.persist !== false;
    this.persistenceFile = options.persistenceFile
      || config.resolvePath(config.get("paths.human_handoffs_file", "data/human_handoffs.json"));
    this._loadPausedSessions();
    for (const [userId, session] of this.sessions) {
      if (session.status === STATUS.EM_ATENDIMENTO) this._scheduleAutoFinalize(userId);
    }
  }

  _loadPausedSessions() {
    if (!this.persistenceEnabled) return;
    try {
      if (!fs.existsSync(this.persistenceFile)) return;
      const data = JSON.parse(fs.readFileSync(this.persistenceFile, "utf8"));
      const now = this.clock();
      for (const item of data.sessions || []) {
        const paused = item.status === STATUS.AGUARDANDO_ANALISTA
          || item.status === STATUS.EM_ATENDIMENTO
          || item.status === STATUS.FINALIZADO;
        const awaitingExpired = item.status === STATUS.AGUARDANDO_ANALISTA
          && now - item.lastSeen >= this.pauseMs;
        if (paused && !awaitingExpired) {
          // FINALIZADO é um estado transitório. Se o processo caiu enquanto
          // limpava o Python, restaura EM_ATENDIMENTO para repetir a liberação.
          const restoredStatus = item.status === STATUS.FINALIZADO
            ? STATUS.EM_ATENDIMENTO
            : item.status;
          this.sessions.set(item.userId, {
            status: restoredStatus,
            lastSeen: item.lastSeen,
            pauseReason: item.pauseReason || null,
            lastUserMessageId: item.lastUserMessageId || null,
            // Sessões antigas não possuíam este campo. lastSeen é a melhor
            // referência segura para migrá-las sem manter travas eternas.
            lastAnalystMessageAt: restoredStatus === STATUS.EM_ATENDIMENTO
              ? (item.lastAnalystMessageAt || item.lastSeen)
              : null,
            closeCandidateAt: item.closeCandidateAt || null,
          });
        }
      }
    } catch (error) {
      operationalLogger.error("conversation_load_failed", { error });
    }
  }

  _persistPausedSessions() {
    if (!this.persistenceEnabled) return;
    try {
      const sessions = [];
      for (const [userId, session] of this.sessions) {
        if (
          session.status === STATUS.AGUARDANDO_ANALISTA
          || session.status === STATUS.EM_ATENDIMENTO
          || session.status === STATUS.FINALIZADO
        ) {
          sessions.push({ userId, ...session });
        }
      }
      fs.mkdirSync(path.dirname(this.persistenceFile), { recursive: true });
      const temporaryFile = `${this.persistenceFile}.tmp`;
      fs.writeFileSync(temporaryFile, JSON.stringify({ sessions }, null, 2), "utf8");
      fs.renameSync(temporaryFile, this.persistenceFile);
    } catch (error) {
      operationalLogger.error("conversation_persist_failed", { error });
    }
  }

  linkUserAliases(canonicalUserId, aliases = []) {
    const ids = [canonicalUserId, ...aliases].filter(Boolean);
    const existing = ids
      .map((id) => ({ id, session: this.sessions.get(id) }))
      .filter((item) => item.session);
    if (!existing.length) return;

    const priority = {
      [STATUS.NORMAL]: 0,
      [STATUS.BOT_RESPONDENDO]: 1,
      [STATUS.AGUARDANDO_ANALISTA]: 2,
      [STATUS.FINALIZADO]: 3,
      [STATUS.EM_ATENDIMENTO]: 4,
    };
    existing.sort(
      (left, right) => (
        (priority[right.session.status] || 0) - (priority[left.session.status] || 0)
        || (right.session.lastSeen || 0) - (left.session.lastSeen || 0)
      )
    );
    const merged = { ...existing[0].session };
    for (const { session } of existing.slice(1)) {
      merged.lastSeen = Math.max(merged.lastSeen || 0, session.lastSeen || 0);
      merged.lastAnalystMessageAt = Math.max(
        merged.lastAnalystMessageAt || 0,
        session.lastAnalystMessageAt || 0
      ) || null;
      merged.lastUserMessageId ||= session.lastUserMessageId || null;
      merged.closeCandidateAt ||= session.closeCandidateAt || null;
    }
    for (const id of ids) {
      if (id !== canonicalUserId) {
        this._clearFinalizeTimer(id);
        this.sessions.delete(id);
      }
    }
    this.sessions.set(canonicalUserId, merged);
    if (merged.status === STATUS.EM_ATENDIMENTO) {
      this._scheduleAutoFinalize(canonicalUserId);
    }
    this._persistPausedSessions();
    operationalLogger.info("conversation_aliases_merged", {
      canonicalUserId,
      aliases,
      status: merged.status,
    });
  }

  _get(userId, touch = true) {
    let session = this.sessions.get(userId);
    const now = this.clock();
    if (!session) {
      session = {
        status: STATUS.NORMAL,
        lastSeen: now,
        pauseReason: null,
        lastUserMessageId: null,
        lastAnalystMessageAt: null,
        closeCandidateAt: null,
      };
      this.sessions.set(userId, session);
    } else if (session.status === STATUS.AGUARDANDO_ANALISTA) {
      if (now - session.lastSeen >= this.pauseMs) {
        session.status = STATUS.NORMAL;
        session.pauseReason = null;
        this._persistPausedSessions();
      }
    } else if (
      session.status !== STATUS.EM_ATENDIMENTO
      && session.status !== STATUS.FINALIZADO
      && now - session.lastSeen >= this.inactivityMs
    ) {
      session.status = STATUS.NORMAL;
      session.pauseReason = null;
    }
    if (touch) {
      session.lastSeen = now;
      if (
        session.status === STATUS.AGUARDANDO_ANALISTA
        || session.status === STATUS.EM_ATENDIMENTO
        || session.status === STATUS.FINALIZADO
      ) {
        this._persistPausedSessions();
      }
    }
    return session;
  }

  isBusy(userId) {
    const session = this._get(userId);
    return session.status === STATUS.BOT_RESPONDENDO;
  }

  markProcessing(userId) {
    const session = this._get(userId);
    session.status = STATUS.BOT_RESPONDENDO;
    session.processingStartedAt = this.clock();
  }

  markDone(userId, engineFallback) {
    if (engineFallback) {
      this.markAwaitingAnalyst(userId, "fallback");
      return;
    }

    const session = this._get(userId);
    // Uma intervenção manual ocorrida durante o processamento tem prioridade
    // e não pode ser desfeita quando a chamada ao motor terminar.
    if (session.status === STATUS.EM_ATENDIMENTO) return;
    session.status = STATUS.NORMAL;
    session.pauseReason = null;
    session.processingStartedAt = null;
    this._persistPausedSessions();
  }

  markAwaitingAnalyst(userId, reason = "fallback") {
    const session = this._get(userId);
    if (session.status === STATUS.EM_ATENDIMENTO) return;
    this._clearFinalizeTimer(userId);
    session.status = STATUS.AGUARDANDO_ANALISTA;
    session.pauseReason = reason;
    session.lastAnalystMessageAt = null;
    session.closeCandidateAt = null;
    session.processingStartedAt = null;
    this._persistPausedSessions();
  }

  pauseForAnalyst(userId) {
    this.recordAnalystResponse(userId);
  }

  recordAnalystResponse(userId, respondedAt = null) {
    const session = this._get(userId);
    const timestamp = respondedAt instanceof Date
      ? respondedAt.getTime()
      : Number(respondedAt);
    session.status = STATUS.EM_ATENDIMENTO;
    session.pauseReason = "human_intervention";
    session.lastAnalystMessageAt = Number.isFinite(timestamp) && timestamp > 0
      ? timestamp
      : this.clock();
    session.closeCandidateAt = null;
    session.processingStartedAt = null;
    this._persistPausedSessions();
    this._scheduleAutoFinalize(userId);
  }

  markAcknowledgementCandidate(userId) {
    const session = this._get(userId, false);
    if (session.status !== STATUS.EM_ATENDIMENTO || !session.lastAnalystMessageAt) return false;
    session.closeCandidateAt = this.clock();
    this._persistPausedSessions();
    this._scheduleAutoFinalize(userId);
    return true;
  }

  resumeBot(userId) {
    const session = this._get(userId);
    this._clearFinalizeTimer(userId);
    session.status = STATUS.NORMAL;
    session.pauseReason = null;
    session.lastUserMessageId = null;
    session.lastAnalystMessageAt = null;
    session.closeCandidateAt = null;
    session.processingStartedAt = null;
    this._persistPausedSessions();
  }

  recordUserMessage(userId, messageId) {
    const session = this._get(userId);
    if (messageId) session.lastUserMessageId = messageId;
    if (session.status === STATUS.EM_ATENDIMENTO && session.closeCandidateAt) {
      session.closeCandidateAt = null;
      this._scheduleAutoFinalize(userId);
    }
    if (this.isPaused(userId, false)) this._persistPausedSessions();
  }

  _finalizeDeadline(session) {
    if (session.status !== STATUS.EM_ATENDIMENTO || !session.lastAnalystMessageAt) return null;
    const regularDeadline = session.lastAnalystMessageAt + this.autoFinalizeMs;
    if (!session.closeCandidateAt) return regularDeadline;
    return Math.min(
      regularDeadline,
      session.closeCandidateAt + this.acknowledgementFinalizeMs
    );
  }

  _clearFinalizeTimer(userId) {
    const timer = this.finalizeTimers.get(userId);
    if (timer) clearTimeout(timer);
    this.finalizeTimers.delete(userId);
  }

  _scheduleAutoFinalize(userId) {
    this._clearFinalizeTimer(userId);
    if (!this.scheduleTimers) return;
    const session = this.sessions.get(userId);
    const deadline = session ? this._finalizeDeadline(session) : null;
    if (!deadline) return;
    const delay = Math.max(0, deadline - this.clock());
    const timer = setTimeout(() => {
      this.finalizeExpired(userId).catch((error) => {
        operationalLogger.error("conversation_auto_finalize_failed", { userId, error });
      });
    }, delay);
    timer.unref?.();
    this.finalizeTimers.set(userId, timer);
  }

  async finalizeExpired(userId) {
    const session = this._get(userId, false);
    if (session.status === STATUS.FINALIZADO) return false;
    const deadline = this._finalizeDeadline(session);
    if (!deadline || this.clock() < deadline) {
      this._scheduleAutoFinalize(userId);
      return false;
    }

    this._clearFinalizeTimer(userId);
    const finalizedAnalystTimestamp = session.lastAnalystMessageAt;
    session.status = STATUS.FINALIZADO;
    session.pauseReason = "auto_finalize";
    this._persistPausedSessions();

    try {
      await this.onAutoFinalize(userId);
      // Uma nova resposta manual pode chegar enquanto o reset do Python está
      // em andamento. Nesse caso, ela inicia um novo prazo e tem prioridade.
      if (
        session.status !== STATUS.FINALIZADO
        || session.lastAnalystMessageAt !== finalizedAnalystTimestamp
      ) {
        return false;
      }
      this.resumeBot(userId);
      console.log(
        `[ConversationManager] Atendimento humano finalizado automaticamente para ${userId}.`
      );
      return true;
    } catch (error) {
      if (session.status === STATUS.FINALIZADO) {
        session.status = STATUS.EM_ATENDIMENTO;
        session.pauseReason = "auto_finalize_failed";
        this._persistPausedSessions();
      }
      throw error;
    }
  }

  isLastUserMessage(userId, messageId) {
    if (!messageId) return false;
    return this._get(userId, false).lastUserMessageId === messageId;
  }

  getLastUserMessageId(userId) {
    return this._get(userId, false).lastUserMessageId;
  }

  canCompleteWithReaction(userId, messageId, targetFromMe) {
    if (!this.isPaused(userId, false) || !messageId) return false;
    const lastUserMessageId = this._get(userId, false).lastUserMessageId;
    if (lastUserMessageId) return lastUserMessageId === messageId;
    // Compatibilidade com pausas persistidas antes do rastreamento de IDs:
    // ainda exige reação do analista e alvo comprovadamente do colaborador.
    return targetFromMe === false;
  }

  isPaused(userId, touch = true) {
    const session = this._get(userId, touch);
    return session.status === STATUS.AGUARDANDO_ANALISTA
      || session.status === STATUS.EM_ATENDIMENTO
      || session.status === STATUS.FINALIZADO;
  }

  getStatus(userId) {
    return this._get(userId, false).status;
  }

  recoverStaleProcessing(maxAgeMs) {
    const now = this.clock();
    let recovered = 0;
    for (const session of this.sessions.values()) {
      if (
        session.status !== STATUS.BOT_RESPONDENDO
        || !session.processingStartedAt
        || now - session.processingStartedAt < maxAgeMs
      ) continue;
      session.status = STATUS.NORMAL;
      session.pauseReason = null;
      session.processingStartedAt = null;
      recovered += 1;
    }
    return recovered;
  }

  pruneInactiveNormal(maxAgeMs) {
    const now = this.clock();
    let removed = 0;
    for (const [userId, session] of this.sessions) {
      if (session.status !== STATUS.NORMAL || now - session.lastSeen < maxAgeMs) continue;
      this._clearFinalizeTimer(userId);
      this.sessions.delete(userId);
      removed += 1;
    }
    return removed;
  }

  getStats() {
    const byStatus = {};
    for (const session of this.sessions.values()) {
      byStatus[session.status] = (byStatus[session.status] || 0) + 1;
    }
    return {
      sessions: this.sessions.size,
      byStatus,
      timerCount: this.finalizeTimers.size,
    };
  }
}

module.exports = { ConversationManager, STATUS };
