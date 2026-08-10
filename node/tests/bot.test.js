const fs = require("fs");
const os = require("os");
const path = require("path");
const {
  AutomaticResponseDeduplicator,
  applySuppressedEngineState,
  BotMessageTracker,
  createCompletionReactionHandler,
  createMessagesUpsertHandler,
  extractText,
  humanHandoffReason,
  isDirectHumanRequest,
  isStandaloneConversationAcknowledgement,
  resolveBufferedMessage,
  shouldSuppressEngineResponse,
} = require("../bot");
const { ConversationManager, STATUS } = require("../conversation_manager");
const { BusinessHoursService } = require("../business_hours");
const { disconnectStatusCode } = require("../login_wpp");
const config = require("../config");

function assert(condition, message) {
  if (!condition) throw new Error(message);
  console.log(`OK: ${message}`);
}

async function main() {
  let dedupeNow = 1_000;
  const deduplicator = new AutomaticResponseDeduplicator({
    windowMs: 90_000,
    clock: () => dedupeNow,
  });
  assert(
    !deduplicator.shouldSuppress("same-user", "Resposta temporária"),
    "primeira resposta automática idêntica é permitida"
  );
  dedupeNow += 8_000;
  assert(
    deduplicator.shouldSuppress("same-user", "  resposta   temporária "),
    "resposta automática idêntica em sequência é suprimida"
  );
  dedupeNow += 91_000;
  assert(
    !deduplicator.shouldSuppress("same-user", "Resposta temporária"),
    "resposta idêntica volta a ser permitida após a janela configurada"
  );

  const trackerDir = fs.mkdtempSync(path.join(os.tmpdir(), "outbound-tracker-"));
  try {
    const trackerFile = path.join(trackerDir, "outbound.json");
    const firstTracker = new BotMessageTracker({
      persist: true,
      persistenceFile: trackerFile,
    });
    const tracked = firstTracker.begin(
      "restart-user@s.whatsapp.net",
      "Resposta automática"
    );
    firstTracker.confirm(tracked, { key: { id: "BOT_BEFORE_RESTART" } });
    const restoredTracker = new BotMessageTracker({
      persist: true,
      persistenceFile: trackerFile,
    });
    assert(
      restoredTracker.consumeIfBotMessage({
        key: {
          remoteJid: "restart-user@s.whatsapp.net",
          fromMe: true,
          id: "BOT_BEFORE_RESTART",
        },
        message: { conversation: "Resposta automática" },
      }),
      "rastreador persistido não confunde saída automática com analista após reinício"
    );
  } finally {
    fs.rmSync(trackerDir, { recursive: true, force: true });
  }

  const engineCalls = [];
  const lateMessages = ["Acredito que foi depositado um valor a mais", ""];
  const consolidated = await resolveBufferedMessage(
    "merge-test@s.whatsapp.net",
    "Verifique o valor depositado",
    { takePending: () => lateMessages.shift() },
    async (_userId, text) => {
      engineCalls.push(text);
      return { text: `resposta ${engineCalls.length}`, matched: true };
    }
  );
  assert(engineCalls.length === 2, "resposta provisória é recalculada com complemento tardio");
  assert(
    consolidated.engineResponse.text === "resposta 2"
      && consolidated.joinedText.includes("valor a mais"),
    "somente a resposta do texto consolidado é mantida para envio"
  );
  assert(
    shouldSuppressEngineResponse({ text: "", suppress_response: true }),
    "atualização informativa marcada pelo Python não é enviada ao WhatsApp"
  );
  assert(
    !shouldSuppressEngineResponse({ text: "Resposta oficial", suppress_response: false }),
    "resposta oficial normal continua sendo enviada"
  );
  const silentHandoffManager = new ConversationManager({ persist: false });
  const silentHandoffUser = "analyst-directed@s.whatsapp.net";
  silentHandoffManager.markProcessing(silentHandoffUser);
  const silentHandoffApplied = applySuppressedEngineState(
    silentHandoffManager,
    silentHandoffUser,
    {
      text: "",
      suppress_response: true,
      fallback: true,
      human_handoff: true,
    },
    "Bom dia Priscila\nFoi sim"
  );
  assert(
    silentHandoffApplied
      && silentHandoffManager.getStatus(silentHandoffUser) === STATUS.AGUARDANDO_ANALISTA,
    "mensagem dirigida à analista fica silenciosa e restaura AGUARDANDO_ANALISTA"
  );

  assert(
    isStandaloneConversationAcknowledgement("Entendido\nObrigada!"),
    "confirmações e agradecimentos puros são reconhecidos após consolidação"
  );
  assert(
    !isStandaloneConversationAcknowledgement("Obrigada, mas meu VA não caiu"),
    "agradecimento acompanhado de dúvida continua seguindo para o RAG"
  );
  let acknowledgementEngineCalls = 0;
  const acknowledgement = await resolveBufferedMessage(
    "ack-conversation@s.whatsapp.net",
    "Entendido\nObrigada!",
    { takePending: () => "" },
    async () => {
      acknowledgementEngineCalls += 1;
      return { text: "resposta antiga indevida", matched: true };
    }
  );
  assert(
    acknowledgementEngineCalls === 0,
    "agradecimento puro não consulta o Python/RAG nem repete a intenção anterior"
  );
  assert(
    acknowledgement.engineResponse.intent_id === "acknowledgement",
    "agradecimento puro produz somente a resposta social configurada"
  );

  assert(
    extractText({ message: { conversation: "  mensagem comum  " } }) === "mensagem comum",
    "extrai e limpa mensagem de texto comum"
  );
  assert(
    extractText({
      message: { ephemeralMessage: { message: { extendedTextMessage: { text: "texto encapsulado" } } } },
    }) === "texto encapsulado",
    "extrai mensagens efêmeras encapsuladas"
  );
  assert(
    extractText({ message: { audioMessage: { ptt: true } } }) === "[ptt]",
    "encaminha nota de voz para o interceptor Python"
  );
  assert(
    extractText({ message: { audioMessage: { ptt: false } } }) === "[audio]",
    "encaminha arquivo de áudio para o interceptor Python"
  );
  assert(
    extractText({ message: { imageMessage: {} } }) === "[imagem_enviada]",
    "sinaliza imagem sem legenda para o Python"
  );
  assert(
    extractText({
      message: { imageMessage: { caption: "  Não consigo entrar no aplicativo  " } },
    }) === "[imagem_enviada]\nNão consigo entrar no aplicativo",
    "sinaliza imagem e preserva a legenda escrita pelo colaborador"
  );
  assert(
    isDirectHumanRequest("Quero falar com um atendente, por favor"),
    "reconhece solicitação direta de atendente"
  );
  assert(
    isDirectHumanRequest("Posso falar com a Equipe de Benefícios?"),
    "reconhece solicitação direta mesmo com acentos"
  );
  assert(
    !isDirectHumanRequest("Como funciona o atendimento no pronto-socorro?"),
    "não confunde atendimento de saúde com solicitação humana"
  );
  assert(
    humanHandoffReason({ fallback: true, text: "qualquer fallback" }, "dúvida") === "fallback_flag",
    "fallback true ativa transbordo"
  );
  assert(
    humanHandoffReason({ fallback: false, candidate_code: "RH002", text: "contato" }, "contato") === "human_candidate",
    "candidato oficial de contato ativa transbordo"
  );
  assert(
    humanHandoffReason({
      fallback: false,
      text: config.get("fallback.message"),
    }, "dúvida") === "fallback_message",
    "texto configurado de fallback ativa transbordo mesmo sem a flag"
  );

  let nightNow = new Date("2026-07-20T22:00:00Z");
  const nightBusinessHours = new BusinessHoursService({
    persist: false,
    clock: () => nightNow,
    timezone: "America/Recife",
  });
  const nightBuffered = [];
  const nightNotices = [];
  const nightManager = new ConversationManager({ persist: false });
  const nightHandler = createMessagesUpsertHandler(
    nightManager,
    { push: (userId, text) => nightBuffered.push({ userId, text }) },
    new BotMessageTracker(),
    async () => {},
    nightBusinessHours,
    async (userId, text) => nightNotices.push({ userId, text })
  );
  const nightUser = "5511444444444@s.whatsapp.net";
  await nightHandler({
    type: "notify",
    messages: [{
      key: { remoteJid: nightUser, fromMe: false, id: "NIGHT_1" },
      message: { conversation: "Oi" },
    }],
  });
  await nightHandler({
    type: "notify",
    messages: [{
      key: { remoteJid: nightUser, fromMe: false, id: "NIGHT_2" },
      message: { conversation: "Meu VA não caiu" },
    }],
  });
  assert(nightBuffered.length === 0, "mensagem noturna não entra no buffer nem alcança a IA");
  assert(nightNotices.length === 1, "aviso noturno é enviado uma única vez por colaborador");
  assert(!nightManager.isPaused(nightUser, false), "aviso noturno não ativa fallback nem trava humana");

  const replayHours = new BusinessHoursService({
    persist: false,
    clock: () => nightNow,
    timezone: "America/Recife",
  });
  const replayNotices = [];
  const replayHandler = createMessagesUpsertHandler(
    new ConversationManager({ persist: false }),
    { push: () => { throw new Error("histórico noturno não deve alcançar o buffer"); } },
    new BotMessageTracker(),
    async () => {},
    replayHours,
    async (userId, text) => replayNotices.push({ userId, text })
  );
  const replayUser = "5511000000001@s.whatsapp.net";
  await replayHandler({
    type: "append",
    messages: [{
      key: { remoteJid: replayUser, fromMe: false, id: "REPLAY_NIGHT" },
      messageTimestamp: new Date("2026-07-20T21:30:00Z").getTime() / 1000,
      message: { conversation: "Mensagem recuperada do histórico" },
    }],
  });
  assert(
    replayNotices.length === 0,
    "sincronização de histórico não envia aviso noturno retrospectivo"
  );
  await replayHandler({
    type: "notify",
    messages: [{
      key: { remoteJid: replayUser, fromMe: false, id: "LIVE_NIGHT" },
      message: { conversation: "Nova mensagem ao vivo" },
    }],
  });
  assert(
    replayNotices.length === 1,
    "após histórico, primeira mensagem noturna ao vivo ainda recebe um único aviso"
  );

  let morningNow = new Date("2026-07-21T11:00:00Z");
  const startupHours = new BusinessHoursService({
    persist: false,
    clock: () => morningNow,
    timezone: "America/Recife",
  });
  const startupHandler = createMessagesUpsertHandler(
    new ConversationManager({ persist: false }),
    { push: () => { throw new Error("histórico não deve ir direto ao buffer"); } },
    new BotMessageTracker(),
    async () => {},
    startupHours,
    async () => { throw new Error("aviso noturno não deve ser enviado pela manhã"); }
  );
  const resolvedAtNight = "5511333333333@s.whatsapp.net";
  const pendingAtNight = "5511222222222@s.whatsapp.net";
  await startupHandler({
    type: "append",
    messages: [
      {
        key: { remoteJid: resolvedAtNight, fromMe: false, id: "HISTORY_USER" },
        messageTimestamp: new Date("2026-07-20T22:00:00Z").getTime() / 1000,
        message: { conversation: "Dúvida da noite" },
      },
      {
        key: { remoteJid: resolvedAtNight, fromMe: true, id: "HISTORY_ANALYST" },
        messageTimestamp: new Date("2026-07-20T22:05:00Z").getTime() / 1000,
        message: { conversation: "Resposta do analista" },
      },
      {
        key: { remoteJid: pendingAtNight, fromMe: false, id: "HISTORY_PENDING" },
        messageTimestamp: new Date("2026-07-20T23:00:00Z").getTime() / 1000,
        message: { conversation: "Minha recarga não caiu" },
      },
    ],
  });
  const recovered = [];
  await startupHours.processPending(async (item) => recovered.push(item));
  assert(recovered.length === 1, "inicialização recupera somente chat cuja última mensagem é do colaborador");
  assert(recovered[0].userId === pendingAtNight, "chat encerrado pelo analista é ignorado na fila matinal");
  assert(nightNotices.length === 1, "recuperação matinal não envia aviso fora de hora atrasado");

  const buffered = [];
  const manager = new ConversationManager({ persist: false });
  const tracker = new BotMessageTracker();
  const resetCalls = [];
  const handler = createMessagesUpsertHandler(
    manager,
    { push: (userId, text) => buffered.push({ userId, text }) },
    tracker,
    async (userId) => resetCalls.push(userId)
  );

  await handler({
    type: "append",
    messages: [{ key: { remoteJid: "ignorado@s.whatsapp.net" }, message: { conversation: "antiga" } }],
  });
  await handler({
    type: "notify",
    messages: [
      { key: { remoteJid: "5511999999999@s.whatsapp.net", fromMe: false }, message: { conversation: "  dúvida  " } },
      { key: { remoteJid: "123@g.us", fromMe: false }, message: { conversation: "grupo" } },
    ],
  });

  assert(buffered.length === 1, "somente mensagens notify individuais recebidas entram no buffer");
  assert(buffered[0].userId === "5511999999999@s.whatsapp.net", "preserva qualquer número individual de teste");
  assert(buffered[0].text === "dúvida", "repassa o texto limpo ao message_buffer");

  const beforeDuplicate = buffered.length;
  const repeatedMessage = {
    key: {
      remoteJid: "5511999999998@s.whatsapp.net",
      fromMe: false,
      id: "REDELIVERED_NOTIFY",
    },
    message: { conversation: "mensagem retransmitida" },
  };
  await handler({ type: "notify", messages: [repeatedMessage] });
  await handler({ type: "notify", messages: [repeatedMessage] });
  assert(
    buffered.length === beforeDuplicate + 1,
    "retransmissão notify com o mesmo messageId entra uma única vez no buffer"
  );

  const bufferedBeforeAssistance = buffered.length;
  const assistedUser = "5511888888888@s.whatsapp.net";
  const tracked = tracker.begin(assistedUser, "resposta automática");
  tracker.confirm(tracked, { key: { id: "BOT_MESSAGE_ID" } });
  await handler({
    type: "notify",
    messages: [{
      key: { remoteJid: assistedUser, fromMe: true, id: "BOT_MESSAGE_ID" },
      message: { conversation: "resposta automática" },
    }],
  });
  assert(!manager.isPaused(assistedUser, false), "resposta enviada pelo script não ativa pausa humana");

  await handler({
    type: "notify",
    messages: [{
      key: { remoteJid: assistedUser, fromMe: true, id: "MANUAL_MESSAGE_ID" },
      message: { conversation: "Olá, vou assumir seu atendimento." },
    }],
  });
  assert(manager.getStatus(assistedUser) === STATUS.EM_ATENDIMENTO, "mensagem manual pausa o bot");
  manager.markDone(assistedUser, false);
  assert(
    manager.getStatus(assistedUser) === STATUS.EM_ATENDIMENTO,
    "fim tardio do processamento não remove a intervenção humana"
  );

  await handler({
    type: "notify",
    messages: [{
      key: { remoteJid: assistedUser, fromMe: false },
      message: { conversation: "Obrigado" },
    }],
  });
  assert(
    buffered.length === bufferedBeforeAssistance,
    "mensagem do usuário pausado não entra no buffer"
  );

  await handler({
    type: "notify",
    messages: [{
      key: { remoteJid: assistedUser, fromMe: true },
      message: { conversation: "#voltarbot" },
    }],
  });
  assert(resetCalls[0] === assistedUser, "comando do analista limpa o contexto Python");
  assert(!manager.isPaused(assistedUser, false), "#voltarbot reativa o atendimento automático");

  await handler({
    type: "notify",
    messages: [{
      key: { remoteJid: assistedUser, fromMe: false },
      message: { conversation: "Nova dúvida" },
    }],
  });
  assert(
    buffered.length === bufferedBeforeAssistance + 1,
    "mensagem volta ao buffer após reativação"
  );

  const reactionUser = "5511555555555@s.whatsapp.net";
  await handler({
    type: "notify",
    messages: [{
      key: { remoteJid: reactionUser, fromMe: false, id: "LAST_COLLABORATOR_MESSAGE" },
      message: { conversation: "Ainda preciso de ajuda" },
    }],
  });
  manager.markAwaitingAnalyst(reactionUser, "fallback");

  await handler({
    type: "notify",
    messages: [{
      key: { remoteJid: reactionUser, fromMe: true, id: "WRONG_REACTION" },
      message: {
        reactionMessage: {
          text: "✅",
          key: { remoteJid: reactionUser, id: "OLDER_MESSAGE", fromMe: false },
        },
      },
    }],
  });
  assert(manager.isPaused(reactionUser, false), "reação em mensagem antiga não encerra atendimento");

  await handler({
    type: "notify",
    messages: [{
      key: { remoteJid: reactionUser, fromMe: false, id: "CUSTOMER_REACTION" },
      message: {
        reactionMessage: {
          text: "✅",
          key: { remoteJid: reactionUser, id: "LAST_COLLABORATOR_MESSAGE", fromMe: false },
        },
      },
    }],
  });
  assert(manager.isPaused(reactionUser, false), "reação do colaborador não encerra atendimento");

  await handler({
    type: "notify",
    messages: [{
      key: { remoteJid: reactionUser, fromMe: true, id: "ANALYST_REACTION" },
      message: {
        reactionMessage: {
          text: "✅",
          key: { remoteJid: reactionUser, id: "LAST_COLLABORATOR_MESSAGE", fromMe: false },
        },
      },
    }],
  });
  assert(!manager.isPaused(reactionUser, false), "✅ do analista na última mensagem reativa o bot");
  assert(resetCalls.includes(reactionUser), "✅ do analista limpa o contexto persistido no Python");

  const eventReactionUser = "5511111111111@s.whatsapp.net";
  const eventManager = new ConversationManager({ persist: false });
  const eventResets = [];
  eventManager.recordUserMessage(eventReactionUser, "EVENT_LAST_USER_MESSAGE");
  eventManager.markAwaitingAnalyst(eventReactionUser, "fallback");
  const reactionHandler = createCompletionReactionHandler(
    eventManager,
    async (userId) => eventResets.push(userId)
  );
  await reactionHandler([{
    // Formato real emitido por Baileys em sock.ev.on("messages.reaction").
    key: {
      remoteJid: eventReactionUser,
      id: "EVENT_LAST_USER_MESSAGE",
      fromMe: false,
    },
    reaction: {
      text: "✅\uFE0F",
      key: {
        remoteJid: eventReactionUser,
        id: "REACTION_MESSAGE_ID",
        fromMe: true,
      },
    },
  }]);
  assert(!eventManager.isPaused(eventReactionUser, false), "evento messages.reaction do analista destrava o bot");
  assert(eventResets[0] === eventReactionUser, "evento messages.reaction limpa o contexto Python");

  const customerReactionUser = "5511000000000@s.whatsapp.net";
  eventManager.recordUserMessage(customerReactionUser, "CUSTOMER_TARGET");
  eventManager.markAwaitingAnalyst(customerReactionUser, "fallback");
  await reactionHandler([{
    key: { remoteJid: customerReactionUser, id: "CUSTOMER_TARGET", fromMe: false },
    reaction: {
      text: "✅",
      key: { remoteJid: customerReactionUser, id: "CUSTOMER_REACTION_ID", fromMe: false },
    },
  }]);
  assert(eventManager.isPaused(customerReactionUser, false), "evento messages.reaction do colaborador é ignorado");

  const legacyReactionUser = "5511999000000@s.whatsapp.net";
  const legacyManager = new ConversationManager({ persist: false });
  legacyManager.markAwaitingAnalyst(legacyReactionUser, "fallback");
  const legacyResets = [];
  const legacyReactionHandler = createCompletionReactionHandler(
    legacyManager,
    async (userId) => legacyResets.push(userId)
  );
  await legacyReactionHandler([{
    key: { remoteJid: legacyReactionUser, id: "LEGACY_USER_MESSAGE", fromMe: false },
    reaction: {
      text: "✅",
      key: { remoteJid: legacyReactionUser, id: "LEGACY_REACTION", fromMe: true },
    },
  }]);
  assert(!legacyManager.isPaused(legacyReactionUser, false), "✅ destrava sessão legada sem lastUserMessageId");
  assert(legacyResets[0] === legacyReactionUser, "sessão legada também limpa o contexto Python");

  const fallbackUser = "5511777777777@s.whatsapp.net";
  manager.markProcessing(fallbackUser);
  manager.markDone(fallbackUser, true);
  assert(manager.getStatus(fallbackUser) === STATUS.AGUARDANDO_ANALISTA, "fallback pausa o usuário para análise");

  const configuredFallbackUser = "5511666666666@s.whatsapp.net";
  manager.markAwaitingAnalyst(configuredFallbackUser, "fallback_message");
  assert(
    manager.getStatus(configuredFallbackUser) === STATUS.AGUARDANDO_ANALISTA,
    "mensagem de fallback muda explicitamente para AGUARDANDO_ANALISTA"
  );

  manager.pauseMs = 1;
  manager.sessions.get(fallbackUser).lastSeen = Date.now() - 10;
  assert(!manager.isPaused(fallbackUser, false), "pausa expira depois do período sem interação");

  const tempDir = fs.mkdtempSync(path.join(os.tmpdir(), "agente-handoff-"));
  const persistenceFile = path.join(tempDir, "handoffs.json");
  try {
    const persistentManager = new ConversationManager({ persistenceFile });
    persistentManager.pauseForAnalyst(assistedUser);
    const restoredManager = new ConversationManager({ persistenceFile });
    assert(restoredManager.isPaused(assistedUser, false), "pausa humana sobrevive à reinicialização do Node");
    restoredManager.resumeBot(assistedUser);
    const resumedManager = new ConversationManager({ persistenceFile });
    assert(!resumedManager.isPaused(assistedUser, false), "reativação remove a pausa persistida");
  } finally {
    fs.rmSync(tempDir, { recursive: true, force: true });
  }

  assert(
    disconnectStatusCode({ error: { output: { statusCode: 401 } } }) === 401,
    "identifica logout 401 no formato de erro do Baileys"
  );

  console.log("\nTestes do bot WhatsApp concluídos.");
}

main().catch((error) => {
  console.error(`FALHOU: ${error.message}`);
  process.exitCode = 1;
});
