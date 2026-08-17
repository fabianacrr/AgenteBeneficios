/**
 * bot.js
 * ------
 * Ponto de entrada do AgenteBeneficios no WhatsApp.
 *
 *   WhatsApp -> Baileys -> Gerenciador de Conversa -> Message Buffer
 *   -> (ponte Python) Pré-processador/Motor Inteligente/Ranking/Contexto
 *   -> Resposta -> WhatsApp
 *
 * Uso:
 *   node node/bot.js
 *
 * Na primeira execução, O QR Code será exibido no terminal 
 */
const { connectToWhatsApp } = require("./login_wpp");
const { MessageBuffer } = require("./message_buffer");
const { ConversationManager, STATUS } = require("./conversation_manager");
const { BusinessHoursService } = require("./business_hours");
const {
  askEngine,
  pythonBridgeManager,
  resetEngineConversation,
} = require("./python_bridge");
const { HealthMonitor } = require("./health_monitor");
const { JidIdentityResolver } = require("./jid_identity");
const { operationalLogger } = require("./operational_logger");
const { correlationRegistry } = require("./correlation_context");
const { SupervisedLearningCapture } = require("./supervised_learning_capture");
const { runStartupDiagnostics } = require("./startup_diagnostics");
const { KnowledgeSyncMonitor } = require("./knowledge_sync_monitor");
const { startAdminServer } = require("./admin_server");
const fs = require("fs");
const path = require("path");
const config = require("./config");

function normalizeForComparison(value) {
  return String(value || "")
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase()
    .replace(/\s+/g, " ")
    .trim();
}

function withTimeout(promise, timeoutMs, label) {
  let timer;
  const timeout = new Promise((_, reject) => {
    timer = setTimeout(() => reject(new Error(`${label} após ${timeoutMs}ms.`)), timeoutMs);
    timer.unref?.();
  });
  return Promise.race([promise, timeout]).finally(() => clearTimeout(timer));
}

function isDirectHumanRequest(text) {
  const normalizedText = normalizeForComparison(text);
  const phrases = config.get("human_handoff.request_phrases", []);
  return phrases.some((phrase) => normalizedText.includes(normalizeForComparison(phrase)));
}

function isHumanAttendanceAcknowledgement(text) {
  const normalizedText = normalizeForComparison(text)
    .replace(/[^\p{L}\p{N}\s]/gu, "")
    .trim();
  if (!normalizedText) return false;
  return config.get("human_attendance.acknowledgement_phrases", [])
    .some((phrase) => (
      normalizedText
      === normalizeForComparison(phrase).replace(/[^\p{L}\p{N}\s]/gu, "").trim()
    ));
}

function isStandaloneConversationAcknowledgement(text) {
  const phrases = new Set(
    config.get("conversation.acknowledgement_phrases", [])
      .map((phrase) => normalizeForComparison(phrase)
        .replace(/[^\p{L}\p{N}\s]/gu, "")
        .trim())
      .filter(Boolean)
  );
  if (!phrases.size) return false;

  // Cada linha deve ser somente uma confirmação/agradecimento. Assim,
  // "obrigada, mas meu VA não caiu" continua seguindo para o RAG.
  const parts = String(text || "")
    .split(/\n+/)
    .map((part) => normalizeForComparison(part)
      .replace(/[^\p{L}\p{N}\s]/gu, "")
      .trim())
    .filter(Boolean);
  return parts.length > 0 && parts.every((part) => phrases.has(part));
}

function humanHandoffReason(engineResponse, originalText) {
  if (isDirectHumanRequest(originalText)) return "explicit_request";
  if (engineResponse?.fallback === true) return "fallback_flag";

  const candidateCodes = new Set(config.get("human_handoff.candidate_codes", ["RH002"]));
  if (candidateCodes.has(engineResponse?.candidate_code)) return "human_candidate";

  const fallbackMessage = normalizeForComparison(config.get("fallback.message", ""));
  const responseText = normalizeForComparison(engineResponse?.text);
  if (fallbackMessage && responseText.includes(fallbackMessage)) return "fallback_message";

  const fallbackOpening = fallbackMessage.split(".")[0];
  if (fallbackOpening && responseText.includes(fallbackOpening)) return "fallback_message";
  return null;
}

function shouldSuppressEngineResponse(engineResponse) {
  return engineResponse?.suppress_response === true
    || (typeof engineResponse?.text === "string" && !engineResponse.text.trim());
}

function applySuppressedEngineState(
  conversationManager,
  userId,
  engineResponse,
  originalText
) {
  const handoffReason = humanHandoffReason(engineResponse, originalText);
  const shouldHandoff = Boolean(
    handoffReason || engineResponse?.human_handoff === true
  );
  if (shouldHandoff) {
    conversationManager.markAwaitingAnalyst(
      userId,
      handoffReason || "analyst_directed_message"
    );
  } else {
    conversationManager.markDone(userId, false);
  }
  return shouldHandoff;
}

async function resolveBufferedMessage(
  userId,
  initialText,
  messageBuffer,
  engine = askEngine,
  metadata = {}
) {
  let joinedText = initialText;
  let engineResponse;
  let mergeCount = 0;
  const maxMerges = Math.max(
    0,
    Number(config.get("message_buffer.max_merges_during_processing", 3))
  );

  while (true) {
    if (isDirectHumanRequest(joinedText)) {
      engineResponse = {
        text: config.get(
          "fallback.message",
          "Sua solicitação será encaminhada para a Equipe de Benefícios."
        ),
        matched: false,
        fallback: true,
        human_handoff: true,
      };
    } else if (isStandaloneConversationAcknowledgement(joinedText)) {
      // Não consulta o RAG nem reaproveita a intenção anterior para mensagens
      // sociais puras. A resposta fixa também permite que o deduplicador do
      // WhatsApp suprima um segundo agradecimento enviado logo em seguida.
      engineResponse = {
        text: config.get(
          "conversation.acknowledgement_message",
          "Por nada! Se precisar de outra ajuda com seus benefícios, é só me chamar."
        ),
        matched: true,
        confidence: 1,
        category: "conversation",
        intent_id: "acknowledgement",
        fallback: false,
      };
    } else {
      engineResponse = await engine(userId, joinedText, metadata);
    }

    if (mergeCount >= maxMerges) break;
    const lateText = messageBuffer.takePending?.(userId) || "";
    if (!lateText) break;
    joinedText = `${joinedText}\n${lateText}`.trim();
    mergeCount += 1;
    operationalLogger.info("pipeline_response_superseded", {
      userId,
      mergeCount,
      mergedTextLength: joinedText.length,
    });
  }
  return { engineResponse, joinedText, mergeCount };
}

class BotMessageTracker {
  constructor(options = {}) {
    this.ttlMs = config.get("human_handoff.outbound_tracking_seconds", 120) * 1000;
    this.persist = options.persist === true;
    this.persistenceFile = options.persistenceFile
      || config.resolvePath(config.get("paths.outbound_messages_file"));
    /** @type {Map<string, Array<{ text: string, messageId: string | null, expiresAt: number }>>} */
    this.entries = new Map();
    this._load();
  }

  _load() {
    if (!this.persist) return;
    try {
      if (!fs.existsSync(this.persistenceFile)) return;
      const data = JSON.parse(fs.readFileSync(this.persistenceFile, "utf8"));
      const now = Date.now();
      for (const item of data.entries || []) {
        if (!item.userId || !item.text || item.expiresAt <= now) continue;
        const entries = this.entries.get(item.userId) || [];
        entries.push({
          text: item.text,
          messageId: item.messageId || null,
          expiresAt: item.expiresAt,
        });
        this.entries.set(item.userId, entries);
      }
    } catch (error) {
      operationalLogger.error("outbound_tracker_load_failed", { error });
    }
  }

  _save() {
    if (!this.persist) return;
    try {
      const entries = [];
      for (const [userId, items] of this.entries) {
        for (const item of items) entries.push({ userId, ...item });
      }
      fs.mkdirSync(path.dirname(this.persistenceFile), { recursive: true });
      const temporary = `${this.persistenceFile}.tmp`;
      fs.writeFileSync(temporary, JSON.stringify({ entries }, null, 2), "utf8");
      fs.renameSync(temporary, this.persistenceFile);
    } catch (error) {
      operationalLogger.error("outbound_tracker_save_failed", { error });
    }
  }

  begin(userId, text) {
    const entry = { text, messageId: null, expiresAt: Date.now() + this.ttlMs };
    const entries = this.entries.get(userId) || [];
    entries.push(entry);
    this.entries.set(userId, entries);
    this._save();
    return entry;
  }

  confirm(entry, sentMessage) {
    entry.messageId = sentMessage?.key?.id || null;
    this._save();
  }

  cancel(userId, entry) {
    const entries = (this.entries.get(userId) || []).filter((item) => item !== entry);
    if (entries.length) this.entries.set(userId, entries);
    else this.entries.delete(userId);
    this._save();
  }

  consumeIfBotMessage(msg, resolvedUserId = null) {
    const userId = resolvedUserId || extractUserId(msg);
    const now = Date.now();
    const entries = (this.entries.get(userId) || []).filter((entry) => entry.expiresAt > now);
    const messageId = msg.key?.id || null;
    const text = extractText(msg);
    const index = entries.findIndex((entry) => (
      (entry.messageId && messageId && entry.messageId === messageId)
      || (!entry.messageId && text && entry.text === text)
    ));

    if (index < 0) {
      if (entries.length) this.entries.set(userId, entries);
      else this.entries.delete(userId);
      return false;
    }

    // Preserve a assinatura até o TTL. O Baileys pode repetir o mesmo eco
    // automático em um sync de histórico após reconexão; removê-la no
    // primeiro consumo faria a repetição parecer uma intervenção humana.
    this.entries.set(userId, entries);
    return true;
  }

  pruneExpired() {
    const now = Date.now();
    let removed = 0;
    for (const [userId, entries] of this.entries) {
      const active = entries.filter((entry) => entry.expiresAt > now);
      removed += entries.length - active.length;
      if (active.length) this.entries.set(userId, active);
      else this.entries.delete(userId);
    }
    if (removed) this._save();
    return removed;
  }

  getStats() {
    let entries = 0;
    for (const values of this.entries.values()) entries += values.length;
    return { users: this.entries.size, entries };
  }
}

class AutomaticResponseDeduplicator {
  constructor(options = {}) {
    this.windowMs = Number(
      options.windowMs
      ?? config.get("whatsapp.duplicate_response_window_seconds", 90) * 1000
    );
    this.clock = options.clock || (() => Date.now());
    this.entries = new Map();
    this.lastPrunedAt = 0;
  }

  _prune(now) {
    if (now - this.lastPrunedAt < this.windowMs) return;
    for (const [userId, entry] of this.entries) {
      if (now - entry.at > this.windowMs) this.entries.delete(userId);
    }
    this.lastPrunedAt = now;
  }

  shouldSuppress(userId, text) {
    const now = this.clock();
    this._prune(now);
    const normalizedText = normalizeForComparison(text);
    const previous = this.entries.get(userId);
    if (
      normalizedText
      && previous
      && previous.text === normalizedText
      && now - previous.at <= this.windowMs
    ) {
      return true;
    }
    this.entries.set(userId, { text: normalizedText, at: now });
    return false;
  }

  release(userId, text) {
    const normalizedText = normalizeForComparison(text);
    const current = this.entries.get(userId);
    if (current?.text === normalizedText) this.entries.delete(userId);
  }
}

function extractUserId(msg) {
  return msg.key?.remoteJid || "";
}

function messageTimestampDate(msg, fallback = new Date()) {
  let value = msg.messageTimestamp;
  if (typeof value === "bigint") value = Number(value);
  else if (value && typeof value.toNumber === "function") value = value.toNumber();
  else if (value && typeof value === "object" && Number.isFinite(value.low)) value = value.low;
  else value = Number(value);
  if (!Number.isFinite(value) || value <= 0) return fallback;
  const milliseconds = value < 1_000_000_000_000 ? value * 1000 : value;
  const date = new Date(milliseconds);
  return Number.isNaN(date.getTime()) ? fallback : date;
}

function isFreshManualMessage(msg, eventDate, now = new Date()) {
  if (!msg.messageTimestamp) return true;
  const maxAgeMs = config.get("whatsapp.manual_message_max_age_seconds") * 1000;
  const age = now.getTime() - eventDate.getTime();
  return age >= -maxAgeMs && age <= maxAgeMs;
}

class HistoryReconciliationGate {
  constructor(processPayload, options = {}) {
    this.processPayload = processPayload;
    this.timeoutMs = options.timeoutMs
      || config.get("whatsapp.history_reconciliation_timeout_seconds", 75) * 1000;
    this.logger = options.logger || operationalLogger;
    this.active = false;
    this.generation = null;
    this.queue = [];
    this.timer = null;
    this.releasing = null;
  }

  begin(generation) {
    if (this.active && this.generation === generation) return;
    this.active = true;
    this.generation = generation;
    if (this.timer) clearTimeout(this.timer);
    this.timer = setTimeout(() => {
      this.release("timeout").catch((error) => {
        this.logger.error("history_reconciliation_release_failed", { generation, error });
      });
    }, this.timeoutMs);
    this.timer.unref?.();
    this.logger.info("history_reconciliation_started", {
      generation,
      timeoutMs: this.timeoutMs,
    });
  }

  hold(payload) {
    if (!this.active || payload?.type !== "notify") return false;
    const inbound = (payload.messages || []).filter((msg) => msg.key?.fromMe !== true);
    if (!inbound.length) return false;
    this.queue.push({ ...payload, messages: inbound });
    this.logger.info("inbound_held_for_history_reconciliation", {
      generation: this.generation,
      messageCount: inbound.length,
      queuedBatches: this.queue.length,
    });
    return true;
  }

  async release(reason = "history_complete") {
    if (this.releasing) return this.releasing;
    if (!this.active && !this.queue.length) return;
    this.active = false;
    if (this.timer) clearTimeout(this.timer);
    this.timer = null;
    const generation = this.generation;
    const queued = this.queue.splice(0);
    this.releasing = (async () => {
      this.logger.info("history_reconciliation_finished", {
        generation,
        reason,
        queuedBatches: queued.length,
      });
      for (const payload of queued) await this.processPayload(payload);
    })().finally(() => {
      this.releasing = null;
    });
    return this.releasing;
  }

  stop() {
    if (this.timer) clearTimeout(this.timer);
    this.timer = null;
    this.active = false;
    this.queue = [];
  }
}

function unwrapMessage(message) {
  let current = message;
  const wrappers = [
    "ephemeralMessage",
    "viewOnceMessage",
    "viewOnceMessageV2",
    "viewOnceMessageV2Extension",
    "documentWithCaptionMessage",
  ];

  while (current) {
    const wrapper = wrappers.find((key) => current[key]?.message);
    if (!wrapper) break;
    current = current[wrapper].message;
  }
  return current;
}

function extractText(msg) {
  const m = unwrapMessage(msg.message);
  if (!m) return "";

  if (m.audioMessage) {
    return m.audioMessage.ptt ? "[ptt]" : "[audio]";
  }

  if (m.imageMessage) {
    const caption = String(m.imageMessage.caption || "").trim();
    return caption ? `[imagem_enviada]\n${caption}` : "[imagem_enviada]";
  }

  return (
    m.conversation ||
    m.extendedTextMessage?.text ||
    m.videoMessage?.caption ||
    m.documentMessage?.caption ||
    m.buttonsResponseMessage?.selectedDisplayText ||
    m.buttonsResponseMessage?.selectedButtonId ||
    m.listResponseMessage?.title ||
    m.listResponseMessage?.singleSelectReply?.selectedRowId ||
    m.templateButtonReplyMessage?.selectedDisplayText ||
    m.templateButtonReplyMessage?.selectedId ||
    ""
  ).trim();
}

function isHumanAuthoredMessage(msg) {
  const message = unwrapMessage(msg.message);
  if (!message) return false;
  const humanMessageTypes = [
    "conversation",
    "extendedTextMessage",
    "imageMessage",
    "videoMessage",
    "audioMessage",
    "documentMessage",
    "stickerMessage",
    "contactMessage",
    "contactsArrayMessage",
    "locationMessage",
    "liveLocationMessage",
  ];
  return humanMessageTypes.some((type) => message[type]);
}

function completionReactionTarget(msg) {
  if (!msg.key?.fromMe) return null;
  const reaction = unwrapMessage(msg.message)?.reactionMessage;
  if (!reaction) return null;
  const allowedReactions = new Set(
    config.get("human_handoff.completion_reactions", ["✅"]).map(normalizeReaction)
  );
  return allowedReactions.has(normalizeReaction(reaction.text)) ? reaction.key || null : null;
}

function normalizeReaction(value) {
  return String(value || "").replace(/[\uFE0E\uFE0F]/g, "").trim();
}

function createCompletionReactionHandler(
  conversationManager,
  resetConversation = async () => {},
  businessHours = null,
  identityResolver = null
) {
  const allowedReactions = new Set(
    config.get("human_handoff.completion_reactions", ["✅"]).map(normalizeReaction)
  );

  return async (updates = []) => {
    for (const update of updates) {
      const targetKey = update?.key || {};
      const reaction = update?.reaction || {};
      const reactionKey = reaction.key || {};
      const rawUserId = targetKey.remoteJid || reactionKey.remoteJid || "";
      const userId = identityResolver?.resolve(rawUserId) || rawUserId;
      const reactionText = normalizeReaction(reaction.text);

      console.log(
        `[WhatsApp] Reação recebida: emoji=${reactionText || "(removida)"} `
        + `chat=${userId || "desconhecido"} fromMe=${reactionKey.fromMe === true} `
        + `alvo=${targetKey.id || "desconhecido"}`
      );

      // reaction.key identifica quem reagiu; key identifica a mensagem-alvo.
      if (!userId || reactionKey.fromMe !== true || !allowedReactions.has(reactionText)) continue;

      const targetId = targetKey.id || "";
      const knownLastMessage = conversationManager.getLastUserMessageId(userId);
      const validCompletion = conversationManager.canCompleteWithReaction(
        userId,
        targetId,
        targetKey.fromMe
      );
      if (!validCompletion) {
        console.log(`[WhatsApp] Reação ${reactionText} ignorada: o alvo não é a última mensagem do colaborador pausado (${userId}).`);
        continue;
      }

      if (!knownLastMessage) {
        console.log(`[WhatsApp] Reação aceita em sessão legada sem lastUserMessageId para ${userId}.`);
      }

      try {
        businessHours?.recordAnalystMessage(userId);
        await resetConversation(userId);
        conversationManager.resumeBot(userId);
        console.log(`[WhatsApp] Atendimento humano encerrado por reação ${reactionText}. Bot reativado para ${userId}.`);
      } catch (error) {
        conversationManager.pauseForAnalyst(userId);
        operationalLogger.error("reaction_completion_failed", { userId, error });
      }
    }
  };
}

function createMessagesUpsertHandler(
  conversationManager,
  messageBuffer,
  botMessageTracker,
  resetConversation = async () => {},
  businessHours = null,
  sendOffHoursNotice = async () => {},
  healthMonitor = null,
  identityResolver = null,
  supervisedLearning = null
) {
  const tracker = botMessageTracker || new BotMessageTracker();
  const autoFinalizeMinutes = config.get("human_attendance.auto_finalize_after_minutes");
  const acknowledgementMinutes = config.get(
    "human_attendance.acknowledgement_finalize_after_minutes"
  );
  const resumeCommands = new Set(
    config.get("human_handoff.resume_commands", ["#fechar", "#voltarbot"])
      .map((command) => String(command).trim().toLowerCase())
  );
  const inboundDedupMs = Math.max(
    1,
    Number(config.get("whatsapp.inbound_dedup_seconds", 3600))
  ) * 1000;
  const inboundDedupMaxEntries = Math.max(
    100,
    Number(config.get("whatsapp.inbound_dedup_max_entries", 10000))
  );
  const seenInboundMessageIds = new Map();

  const isDuplicateInbound = (msg) => {
    const messageId = msg.key?.id;
    if (!messageId) return false;
    const now = Date.now();
    const knownUntil = seenInboundMessageIds.get(messageId) || 0;
    if (knownUntil > now) return true;
    seenInboundMessageIds.set(messageId, now + inboundDedupMs);
    while (seenInboundMessageIds.size > inboundDedupMaxEntries) {
      const oldest = seenInboundMessageIds.keys().next().value;
      if (oldest === undefined) break;
      seenInboundMessageIds.delete(oldest);
    }
    return false;
  };

  return async ({ messages = [], type }) => {
    if (type !== "notify" && type !== "append") return;

    if (type === "append" && messages.length) {
      operationalLogger.info("history_batch_received", {
        messageCount: messages.length,
      });
    }

    const orderedMessages = type === "append"
      ? [...messages].sort(
        (left, right) => messageTimestampDate(left).getTime() - messageTimestampDate(right).getTime()
      )
      : messages;

    for (const msg of orderedMessages) {
      const rawUserId = extractUserId(msg);
      let userId = identityResolver?.resolveMessage(msg) || rawUserId;
      const trackedBotEcho = Boolean(
        msg.key?.fromMe === true
        && tracker.consumeIfBotMessage(msg, userId)
      );
      if (
        msg.key?.fromMe === true
        && !trackedBotEcho
        && isHumanAuthoredMessage(msg)
        && rawUserId.endsWith("@s.whatsapp.net")
        && userId === rawUserId
        && typeof identityResolver?.resolvePhoneAlias === "function"
      ) {
        userId = await identityResolver.resolvePhoneAlias(rawUserId);
      }
      if (type === "notify") {
        if (isDuplicateInbound(msg)) {
          operationalLogger.warn("duplicate_inbound_suppressed", {
            userId: userId || null,
            rawUserId: rawUserId || null,
            messageId: msg.key?.id || null,
          });
          continue;
        }
        healthMonitor?.recordReceived();
        if (userId && msg.key?.fromMe !== true) {
          correlationRegistry.begin(userId, msg.key?.id || null);
        }
        operationalLogger.info("message_received", {
          userId: userId || null,
          rawUserId: rawUserId || null,
          remoteJidAlt: msg.key?.remoteJidAlt || null,
          messageId: msg.key?.id || null,
          fromMe: msg.key?.fromMe === true,
          upsertType: type,
        });
        console.log("[WhatsApp] Mensagem recebida de:", userId || "remetente desconhecido");
      }

      if (!userId) {
        console.log("[WhatsApp] Mensagem ignorada: remetente não identificado.");
        continue;
      }

      // O AgenteBeneficios atende apenas conversas individuais.
      if (userId.endsWith("@g.us")) {
        console.log("[WhatsApp] Mensagem ignorada: conversa em grupo.");
        continue;
      }
      if (userId === "status@broadcast" || userId.endsWith("@newsletter")) continue;

      const eventDate = messageTimestampDate(msg, businessHours?.clock?.() || new Date());
      if (type === "append") {
        if (msg.key.fromMe) {
          if (trackedBotEcho) continue;
          // Mesmo uma resposta histórica antiga encerra uma pendência noturna
          // na fila. Somente mensagens recentes restauram a trava operacional.
          if (isHumanAuthoredMessage(msg)) {
            businessHours?.recordAnalystMessage(userId, eventDate);
          }
          if (
            isHumanAuthoredMessage(msg)
            && msg.messageTimestamp
            && isFreshManualMessage(
              msg,
              eventDate,
              businessHours?.clock?.() || new Date()
            )
          ) {
            conversationManager.recordAnalystResponse(userId, eventDate);
            operationalLogger.info("analyst_manual_message_detected", {
              userId,
              rawUserId,
              messageId: msg.key?.id || null,
              recoveredAfterRestart: true,
              messageTimestamp: eventDate.toISOString(),
            });
          }
          continue;
        }
        // Recuperação segura de mensagens recebidas enquanto o bot estava
        // desligado: somente as recentes e originalmente fora do expediente.
        if (!businessHours || businessHours.isOpen(eventDate) || !businessHours.isRecent(eventDate)) continue;
        const historicalText = extractText(msg);
        if (!historicalText) continue;
        // O histórico é analisado como um lote. Não envia aviso retrospectivo
        // antes de sabermos se a última mensagem do chat foi do colaborador ou
        // do analista. Uma nova mensagem ao vivo ainda poderá solicitar o aviso.
        businessHours.recordUserMessage(
          userId,
          historicalText,
          msg.key?.id,
          eventDate,
          { requestNotice: false }
        );
        console.log(`[WhatsApp] Mensagem histórica noturna recuperada para ${userId}.`);
        continue;
      }

      if (msg.key.fromMe) {
        const reactionTarget = completionReactionTarget(msg);
        if (reactionTarget) {
          const validCompletion = conversationManager.canCompleteWithReaction(
            userId,
            reactionTarget.id,
            reactionTarget.fromMe
          );
          if (!validCompletion) {
            console.log(`[WhatsApp] Reação ✅ ignorada: não aponta para a última mensagem do colaborador em atendimento (${userId}).`);
            continue;
          }

          try {
            businessHours?.recordAnalystMessage(userId);
            await resetConversation(userId);
            conversationManager.resumeBot(userId);
            console.log(`[WhatsApp] Atendimento humano encerrado por reação ✅. Bot reativado para ${userId}.`);
          } catch (error) {
            conversationManager.pauseForAnalyst(userId);
            operationalLogger.error("reaction_completion_failed", { userId, error });
          }
          continue;
        }

        if (trackedBotEcho) {
          console.log(`[WhatsApp] Saída automática confirmada para ${userId}; pausa não ativada.`);
          continue;
        }
        if (!isHumanAuthoredMessage(msg)) continue;
        if (!isFreshManualMessage(msg, eventDate, businessHours?.clock?.() || new Date())) {
          operationalLogger.warn("historical_from_me_ignored", {
            userId,
            messageId: msg.key?.id || null,
            messageTimestamp: eventDate.toISOString(),
          });
          continue;
        }

        businessHours?.recordAnalystMessage(userId, eventDate);

        const analystText = extractText(msg).toLowerCase();
        if (resumeCommands.has(analystText)) {
          try {
            await resetConversation(userId);
            conversationManager.resumeBot(userId);
            console.log(`[WhatsApp] Bot e contexto reativados pelo analista para ${userId} (${analystText}).`);
          } catch (error) {
            conversationManager.pauseForAnalyst(userId);
            operationalLogger.error("resume_command_failed", { userId, error });
          }
        } else {
          conversationManager.recordAnalystResponse(userId);
          supervisedLearning?.recordAnalystAnswer(userId, extractText(msg), {
            analyst: msg.pushName || "linked_whatsapp_analyst",
            messageId: msg.key?.id || null,
          });
          operationalLogger.info("analyst_manual_message_detected", {
            userId,
            rawUserId,
            messageId: msg.key?.id || null,
            recoveredAfterRestart: false,
          });
          console.log(
            `[WhatsApp] Resposta manual do analista registrada para ${userId}; `
            + `inatividade reiniciada (${autoFinalizeMinutes} min).`
          );
        }
        continue;
      }

      if (!msg.message) {
        console.log("[WhatsApp] Mensagem ignorada: conteúdo vazio.");
        continue;
      }

      const text = extractText(msg);
      console.log("[WhatsApp] Texto extraído:", text || "(tipo de mensagem não suportado)");

      try {
        await conversationManager.finalizeExpired(userId);
      } catch (error) {
        operationalLogger.error("expired_attendance_release_failed", { userId, error });
      }

      if (isHumanAuthoredMessage(msg)) conversationManager.recordUserMessage(userId, msg.key?.id);

      if (conversationManager.isPaused(userId)) {
        if (
          conversationManager.getStatus(userId) === STATUS.EM_ATENDIMENTO
          && isHumanAttendanceAcknowledgement(text)
          && conversationManager.markAcknowledgementCandidate(userId)
        ) {
          console.log(
            `[WhatsApp] Encerramento provável detectado para ${userId}; `
            + `aguardando ${acknowledgementMinutes} min sem nova mensagem.`
          );
        }
        console.log(`[WhatsApp] Bot pausado para ${userId}; mensagem entregue apenas ao analista.`);
        correlationRegistry.complete(userId);
        continue;
      }

      if (!text) continue;

      if (businessHours && !businessHours.isOpen(eventDate)) {
        const queued = businessHours.recordUserMessage(userId, text, msg.key?.id, eventDate);
        console.log(`[WhatsApp] Fora do expediente: mensagem de ${userId} adicionada à fila noturna.`);
        if (queued.shouldNotify && !businessHours.isOpen()) {
          try {
            await sendOffHoursNotice(userId, queued.noticeMessage);
            console.log(`[WhatsApp] Aviso de fora do expediente enviado uma vez para ${userId}.`);
          } catch (error) {
            businessHours.allowNoticeRetry(userId);
            operationalLogger.error("off_hours_notice_failed", { userId, error });
          }
        }
        correlationRegistry.complete(userId);
        continue;
      }

      const pending = businessHours?.takePendingForUser(userId);
      if (pending) {
        messageBuffer.push(userId, pending.text);
        console.log(`[WhatsApp] Pendência noturna recuperada para ${userId}.`);
      }

      if (conversationManager.isBusy(userId)) {
        console.log(`[WhatsApp] ${userId} já está em processamento; mensagem será mantida no buffer.`);
      }

      messageBuffer.push(userId, text);
      console.log(`[WhatsApp] Mensagem encaminhada ao buffer para ${userId}.`);
    }
  };
}

async function main() {
  const releaseInstanceLock = acquireInstanceLock();
  let connectionManager;
  let healthMonitor;
  const adminServer = startAdminServer({
    getConnectionManager: () => connectionManager,
  });
  const knowledgeSyncMonitor = new KnowledgeSyncMonitor();
  if (config.get("google_sheets.sync_on_startup", true) === true) {
    // Falha do Google não derruba o atendimento: o sincronizador preserva a
    // última base local válida e registra o motivo.
    await knowledgeSyncMonitor.checkNow();
  }
  const startupDiagnostics = await runStartupDiagnostics();
  operationalLogger.info("startup_diagnostics", startupDiagnostics);
  if (!startupDiagnostics.ok) {
    operationalLogger.warn("startup_diagnostics_degraded", startupDiagnostics);
    if (startupDiagnostics.environment === "production") {
      releaseInstanceLock();
      throw new Error(
        "Inicialização de produção bloqueada: corrija as falhas do preflight antes de iniciar."
      );
    }
  }
  const conversationManager = new ConversationManager({
    onAutoFinalize: resetEngineConversation,
  });
  const businessHours = new BusinessHoursService();
  const identityResolver = new JidIdentityResolver({
    onLinked: (canonical, aliases) => {
      conversationManager.linkUserAliases(canonical, aliases);
      businessHours.linkUserAliases(canonical, aliases);
    },
  });
  const botMessageTracker = new BotMessageTracker({ persist: true });
  const automaticResponseDeduplicator = new AutomaticResponseDeduplicator();
  const supervisedLearning = new SupervisedLearningCapture();

  let sock;
  let businessHoursStarted = false;
  const recoveryMessages = new Map();

  const sendAutomaticMessage = async (userId, text) => {
    const currentSocket = connectionManager?.getSocket?.() || sock;
    if (
      !currentSocket
      || (connectionManager && connectionManager.getStats().status !== "open")
    ) {
      throw new Error("Socket do WhatsApp indisponível ou não aberto.");
    }
    if (automaticResponseDeduplicator.shouldSuppress(userId, text)) {
      operationalLogger.warn("duplicate_response_suppressed", {
        userId,
        textLength: text.length,
        reason: "identical_automatic_response_within_window",
        windowSeconds: automaticResponseDeduplicator.windowMs / 1000,
      });
      return { key: { id: null }, suppressed: true };
    }
    const trackedMessage = botMessageTracker.begin(userId, text);
    const startedAt = Date.now();
    const timeoutMs = config.get("whatsapp.send_timeout_seconds") * 1000;
    operationalLogger.info("whatsapp_send_started", { userId, textLength: text.length });
    try {
      const sentMessage = await withTimeout(
        currentSocket.sendMessage(userId, { text }),
        timeoutMs,
        "Timeout de envio"
      );
      botMessageTracker.confirm(trackedMessage, sentMessage);
      healthMonitor?.recordSent();
      operationalLogger.info("whatsapp_send_confirmed", {
        userId,
        messageId: sentMessage?.key?.id || null,
        durationMs: Date.now() - startedAt,
      });
      return sentMessage;
    } catch (error) {
      automaticResponseDeduplicator.release(userId, text);
      // Mantém o rastreador até o TTL: um sendMessage que excedeu o timeout
      // pode concluir depois. O eco fromMe tardio ainda precisa ser reconhecido
      // como saída do bot, nunca como intervenção manual.
      operationalLogger.error("whatsapp_send_failed", {
        userId,
        durationMs: Date.now() - startedAt,
        error,
      });
      connectionManager?.requestReconnect?.("send_failed");
      throw error;
    }
  };

  const messageBuffer = new MessageBuffer(async (userId, joinedText) => {
    if (!joinedText) return;
    const correlationId = correlationRegistry.get(userId)
      || correlationRegistry.begin(userId);
    if (conversationManager.isPaused(userId, false)) {
      console.log(`[WhatsApp] Buffer descartado: atendimento humano ativo para ${userId}.`);
      correlationRegistry.complete(userId);
      return;
    }

    conversationManager.markProcessing(userId);
    const processingStartedAt = Date.now();
    operationalLogger.info("pipeline_started", {
      userId,
      correlationId,
      textLength: joinedText.length,
    });
    try {
      const currentSocket = connectionManager?.getSocket?.() || sock;
      if (!currentSocket) throw new Error("Socket do WhatsApp indisponível.");
      try {
        await currentSocket.sendPresenceUpdate("composing", userId);
      } catch (presenceError) {
        // Falha de presença não deve impedir o processamento da pergunta.
        operationalLogger.warn("whatsapp_presence_failed", { userId, error: presenceError });
      }
      const resolved = await resolveBufferedMessage(
        userId,
        joinedText,
        messageBuffer,
        askEngine,
        { correlationId }
      );
      const { engineResponse } = resolved;
      joinedText = resolved.joinedText;
      if (isDirectHumanRequest(joinedText)) {
        console.log(`[WhatsApp] Solicitação direta de atendimento humano detectada para ${userId}.`);
      }

      // Um analista pode assumir o atendimento enquanto a IA processa.
      if (conversationManager.isPaused(userId, false)) {
        console.log(`[WhatsApp] Resposta automática cancelada: atendimento humano ativo para ${userId}.`);
        return;
      }

      if (shouldSuppressEngineResponse(engineResponse)) {
        const suppressedHumanHandoff = applySuppressedEngineState(
          conversationManager,
          userId,
          engineResponse,
          joinedText
        );
        operationalLogger.info("pipeline_response_suppressed", {
          userId,
          correlationId,
          durationMs: Date.now() - processingStartedAt,
          intentId: engineResponse?.intent_id || null,
          humanHandoff: suppressedHumanHandoff,
        });
        correlationRegistry.complete(userId);
        return;
      }

      const handoffReason = humanHandoffReason(engineResponse, joinedText);
      if (handoffReason) {
        // Ativa a trava antes do envio. Assim, qualquer nova mensagem que
        // chegue durante o sendMessage já será descartada pelo listener.
        conversationManager.markAwaitingAnalyst(userId, handoffReason);
        supervisedLearning.recordHandoff(
          userId,
          joinedText,
          engineResponse,
          correlationId
        );
      }

      await sendAutomaticMessage(userId, engineResponse.text);
      if (handoffReason) {
        console.log(`[WhatsApp] Transbordo humano ativado (${handoffReason}). Bot pausado para ${userId}.`);
      } else {
        conversationManager.markDone(userId, false);
      }
      operationalLogger.info("pipeline_finished", {
        userId,
        correlationId,
        durationMs: Date.now() - processingStartedAt,
        fallback: Boolean(handoffReason),
      });
      correlationRegistry.complete(userId);
    } catch (err) {
      operationalLogger.error("pipeline_failed", {
        userId,
        durationMs: Date.now() - processingStartedAt,
        error: err,
      });
      // Falha de transporte não é solicitação de atendimento humano. Manter
      // NORMAL permite que uma mensagem futura seja processada após reconexão.
      conversationManager.markDone(userId, false);
      recoveryMessages.set(userId, joinedText);
      operationalLogger.warn("pipeline_queued_for_recovery", { userId });
    }
  });
  const runtimeHealth = {
    recordReceived: () => healthMonitor?.recordReceived(),
  };
  const handleMessagesUpsert = createMessagesUpsertHandler(
    conversationManager,
    messageBuffer,
    botMessageTracker,
    resetEngineConversation,
    businessHours,
    sendAutomaticMessage,
    runtimeHealth,
    identityResolver,
    supervisedLearning
  );
  const historyReconciliation = new HistoryReconciliationGate(
    (payload) => handleMessagesUpsert(payload)
  );
  const handleCompletionReactions = createCompletionReactionHandler(
    conversationManager,
    resetEngineConversation,
    businessHours,
    identityResolver
  );

  const processPending = async (pending) => {
    if (conversationManager.isPaused(pending.userId, false)) {
      console.log(`[WhatsApp] Pendência noturna ignorada: atendimento humano ativo para ${pending.userId}.`);
      return;
    }
    messageBuffer.push(pending.userId, pending.text);
    console.log(`[WhatsApp] Pendência noturna encaminhada ao buffer para ${pending.userId}.`);
  };

  const registerSocket = (connectedSock, generation = 0) => {
    sock = connectedSock;
    if (config.get("whatsapp.sync_full_history", true) === true) {
      historyReconciliation.begin(generation);
    }
    const safeUpsert = (payload) => {
      const held = historyReconciliation.hold(payload);
      const immediatePayload = held
        ? {
          ...payload,
          messages: (payload.messages || []).filter((msg) => msg.key?.fromMe === true),
        }
        : payload;
      if (!immediatePayload.messages?.length) return;
      Promise.resolve(handleMessagesUpsert(immediatePayload)).catch((error) => {
        operationalLogger.error("messages_upsert_handler_failed", { error });
      });
    };
    const safeReaction = (payload) => {
      Promise.resolve(handleCompletionReactions(payload)).catch((error) => {
        operationalLogger.error("messages_reaction_handler_failed", { error });
      });
    };
    const connectionUpdate = ({ connection }) => {
      if (connection !== "open") return;
      if (!businessHoursStarted) {
        businessHoursStarted = true;
        businessHours.start(processPending);
      } else {
        businessHours.processPending(processPending).catch((error) => {
          operationalLogger.error("pending_queue_processing_failed", { error });
        });
      }
      for (const [userId, text] of recoveryMessages) {
        recoveryMessages.delete(userId);
        messageBuffer.push(userId, text);
        operationalLogger.info("pipeline_recovered_after_reconnect", { userId });
      }
    };
    const historySet = (payload = {}) => {
      const {
        contacts = [], messages = [], isLatest = false, progress = null,
      } = payload;
      identityResolver.ingestContacts(contacts);
      Promise.resolve(
        messages.length
          ? handleMessagesUpsert({ messages, type: "append" })
          : undefined
      ).then(() => {
        if (isLatest === true || Number(progress) >= 100) {
          return historyReconciliation.release("history_complete");
        }
        return undefined;
      }).catch(
        (error) => operationalLogger.error("history_messages_handler_failed", { error })
      );
    };
    const contactsUpsert = (contacts = []) => identityResolver.ingestContacts(contacts);
    const phoneNumberShare = ({ lid, jid } = {}) => identityResolver.register(lid, jid);
    identityResolver.setPhoneLookup((phoneJid) => connectedSock.onWhatsApp(phoneJid));
    connectedSock.ev.on("messages.upsert", safeUpsert);
    connectedSock.ev.on("messages.reaction", safeReaction);
    connectedSock.ev.on("connection.update", connectionUpdate);
    connectedSock.ev.on("messaging-history.set", historySet);
    connectedSock.ev.on("contacts.upsert", contactsUpsert);
    connectedSock.ev.on("contacts.update", contactsUpsert);
    connectedSock.ev.on("chats.phoneNumberShare", phoneNumberShare);
    console.log("[WhatsApp] Listeners de mensagens, reações, histórico e identidade registrados.");
    return {
      listenerCounts: {
        messagesUpsert: 1,
        messagesReaction: 1,
        connectionUpdate: 1,
        historySet: 1,
        contacts: 2,
        phoneNumberShare: 1,
      },
      getListenerCounts: () => ({
        messagesUpsert: connectedSock.ev.listenerCount?.("messages.upsert") || 1,
        messagesReaction: connectedSock.ev.listenerCount?.("messages.reaction") || 1,
        connectionUpdate: connectedSock.ev.listenerCount?.("connection.update") || 2,
        historySet: connectedSock.ev.listenerCount?.("messaging-history.set") || 1,
        contacts: (
          (connectedSock.ev.listenerCount?.("contacts.upsert") || 1)
          + (connectedSock.ev.listenerCount?.("contacts.update") || 1)
        ),
        phoneNumberShare: (
          connectedSock.ev.listenerCount?.("chats.phoneNumberShare") || 1
        ),
      }),
      cleanup: () => {
        identityResolver.setPhoneLookup(null);
        connectedSock.ev.off("messages.upsert", safeUpsert);
        connectedSock.ev.off("messages.reaction", safeReaction);
        connectedSock.ev.off("connection.update", connectionUpdate);
        connectedSock.ev.off("messaging-history.set", historySet);
        connectedSock.ev.off("contacts.upsert", contactsUpsert);
        connectedSock.ev.off("contacts.update", contactsUpsert);
        connectedSock.ev.off("chats.phoneNumberShare", phoneNumberShare);
      },
    };
  };

  connectionManager = await connectToWhatsApp(registerSocket);
  healthMonitor = new HealthMonitor({
    connection: connectionManager,
    messageBuffer,
    conversationManager,
    pythonBridge: pythonBridgeManager,
    botMessageTracker,
    businessHours,
  });
  healthMonitor.start();
  knowledgeSyncMonitor.start();

  process.on("unhandledRejection", (error) => {
    operationalLogger.error("unhandled_rejection", {
      error: error instanceof Error ? error : new Error(String(error)),
    });
  });
  process.on("uncaughtExceptionMonitor", (error) => {
    operationalLogger.error("uncaught_exception", { error });
  });
  process.on("warning", (warning) => {
    operationalLogger.warn("node_warning", { error: warning });
  });

  const shutdown = () => {
    adminServer?.close();
    knowledgeSyncMonitor.stop();
    healthMonitor?.stop();
    businessHours.stop();
    messageBuffer.stop();
    historyReconciliation.stop();
    connectionManager?.stop();
    releaseInstanceLock();
  };
  process.once("SIGINT", () => { shutdown(); process.exit(0); });
  process.once("SIGTERM", () => { shutdown(); process.exit(0); });
  process.once("exit", releaseInstanceLock);

  console.log("[AgenteBeneficios] Bot iniciado. Aguardando mensagens...");
}

function acquireInstanceLock(options = {}) {
  const lockFile = options.lockFile
    || config.resolvePath(config.get("paths.bot_lock_file"));
  fs.mkdirSync(path.dirname(lockFile), { recursive: true });
  if (fs.existsSync(lockFile)) {
    const existingPid = Number(fs.readFileSync(lockFile, "utf8").trim());
    if (Number.isInteger(existingPid) && existingPid > 0 && existingPid !== process.pid) {
      try {
        process.kill(existingPid, 0);
        throw new Error(
          `Já existe uma instância do bot ativa (PID ${existingPid}). `
          + "Encerre-a antes de iniciar outra."
        );
      } catch (error) {
        if (!["ESRCH", "EINVAL"].includes(error.code)) throw error;
      }
    }
  }
  fs.writeFileSync(lockFile, String(process.pid), "utf8");
  let released = false;
  return () => {
    if (released) return;
    released = true;
    try {
      if (fs.readFileSync(lockFile, "utf8").trim() === String(process.pid)) {
        fs.unlinkSync(lockFile);
      }
    } catch (error) {
      if (error.code !== "ENOENT") {
        operationalLogger.error("instance_lock_release_failed", { error });
      }
    }
  };
}

if (require.main === module) {
  main().catch((err) => {
    operationalLogger.error("bot_startup_fatal", { error: err });
    process.exit(1);
  });
}

module.exports = {
  applySuppressedEngineState,
  AutomaticResponseDeduplicator,
  BotMessageTracker,
  HistoryReconciliationGate,
  acquireInstanceLock,
  completionReactionTarget,
  createCompletionReactionHandler,
  createMessagesUpsertHandler,
  extractText,
  extractUserId,
  humanHandoffReason,
  isDirectHumanRequest,
  isHumanAttendanceAcknowledgement,
  isStandaloneConversationAcknowledgement,
  isHumanAuthoredMessage,
  isFreshManualMessage,
  main,
  messageTimestampDate,
  normalizeForComparison,
  resolveBufferedMessage,
  shouldSuppressEngineResponse,
  unwrapMessage,
  withTimeout,
};
