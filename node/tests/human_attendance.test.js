const {
  BotMessageTracker,
  HistoryReconciliationGate,
  createMessagesUpsertHandler,
} = require("../bot");
const { ConversationManager, STATUS } = require("../conversation_manager");
const { JidIdentityResolver } = require("../jid_identity");

function assert(condition, message) {
  if (!condition) throw new Error(message);
  console.log(`OK: ${message}`);
}

function userMessage(userId, text, id) {
  return {
    type: "notify",
    messages: [{
      key: { remoteJid: userId, fromMe: false, id },
      message: { conversation: text },
    }],
  };
}

async function main() {
  const minute = 60 * 1000;
  let now = new Date("2026-07-23T13:00:00Z").getTime();
  const resetCalls = [];
  const buffered = [];
  const manager = new ConversationManager({
    persist: false,
    scheduleTimers: false,
    clock: () => now,
    onAutoFinalize: async (userId) => resetCalls.push(userId),
  });
  const handler = createMessagesUpsertHandler(
    manager,
    { push: (userId, text) => buffered.push({ userId, text }) },
    new BotMessageTracker()
  );

  const raceUser = "analyst-during-buffer@s.whatsapp.net";
  await handler(userMessage(raceUser, "Meu cartão não passou", "RACE_USER"));
  await handler({
    type: "notify",
    messages: [{
      key: { remoteJid: raceUser, fromMe: true, id: "RACE_ANALYST" },
      messageTimestamp: Date.now() / 1000,
      message: { conversation: "Olá, vou verificar seu caso." },
    }],
  });
  assert(
    manager.getStatus(raceUser) === STATUS.EM_ATENDIMENTO,
    "mensagem manual durante a janela do buffer trava o atendimento"
  );
  assert(
    manager.isPaused(raceUser, false),
    "checagem anterior ao envio final descarta resposta automática após intervenção"
  );

  const aliasManager = new ConversationManager({
    persist: false,
    scheduleTimers: false,
  });
  const aliasResolver = new JidIdentityResolver({
    persist: false,
    onLinked: (canonical, aliases) => aliasManager.linkUserAliases(canonical, aliases),
  });
  const lid = "270681740718149@lid";
  const phoneJid = "558499999999@s.whatsapp.net";
  aliasResolver.register(lid, phoneJid);
  const aliasBuffered = [];
  const aliasHandler = createMessagesUpsertHandler(
    aliasManager,
    { push: (userId, text) => aliasBuffered.push({ userId, text }) },
    new BotMessageTracker(),
    async () => {},
    null,
    async () => {},
    null,
    aliasResolver
  );
  await aliasHandler({
    type: "notify",
    messages: [{
      key: { remoteJid: phoneJid, fromMe: true, id: "ALIAS_ANALYST" },
      messageTimestamp: Date.now() / 1000,
      message: { conversation: "Vou assumir este atendimento." },
    }],
  });
  await aliasHandler(userMessage(lid, "Meu cartão não passou", "ALIAS_USER"));
  assert(
    aliasManager.getStatus(lid) === STATUS.EM_ATENDIMENTO,
    "intervenção no JID telefônico pausa a mesma conversa recebida como LID"
  );
  assert(
    aliasBuffered.length === 0,
    "mensagem LID não alcança o buffer após intervenção registrada no JID telefônico"
  );

  const lookupLid = "43374925115629@lid";
  const lookupPhone = "558193337788@s.whatsapp.net";
  const lookupManager = new ConversationManager({
    persist: false,
    scheduleTimers: false,
  });
  const lookupResolver = new JidIdentityResolver({
    persist: false,
    phoneLookup: async (phoneJid) => [{
      jid: phoneJid,
      exists: true,
      lid: lookupLid,
    }],
    onLinked: (canonical, aliases) => lookupManager.linkUserAliases(canonical, aliases),
  });
  const lookupBuffered = [];
  const lookupHandler = createMessagesUpsertHandler(
    lookupManager,
    { push: (userId, text) => lookupBuffered.push({ userId, text }) },
    new BotMessageTracker(),
    async () => {},
    null,
    async () => {},
    null,
    lookupResolver
  );
  await lookupHandler({
    type: "append",
    messages: [{
      key: { remoteJid: lookupPhone, fromMe: true, id: "LOOKUP_ANALYST" },
      messageTimestamp: Date.now() / 1000,
      message: { conversation: "*Nicolly:* Vou assumir este atendimento." },
    }],
  });
  await lookupHandler(userMessage(
    lookupLid,
    "Isso é de acordo com a gestão ou é geral?",
    "LOOKUP_USER"
  ));
  assert(
    lookupResolver.resolve(lookupPhone) === lookupLid,
    "consulta onWhatsApp vincula automaticamente o telefone ao LID"
  );
  assert(
    lookupManager.getStatus(lookupLid) === STATUS.EM_ATENDIMENTO,
    "resposta manual recuperada pelo telefone pausa o mesmo chat recebido como LID"
  );
  assert(
    lookupBuffered.length === 0,
    "pergunta posterior fica silenciosa durante as 4 horas do atendimento humano"
  );

  const recoveredUser = "recovered-manual@s.whatsapp.net";
  await aliasHandler({
    type: "append",
    messages: [{
      key: { remoteJid: recoveredUser, fromMe: true, id: "RECOVERED_ANALYST" },
      messageTimestamp: Date.now() / 1000,
      message: { conversation: "Analista respondeu antes do reinício." },
    }],
  });
  assert(
    aliasManager.getStatus(recoveredUser) === STATUS.EM_ATENDIMENTO,
    "mensagem manual recente recuperada após reinício restaura EM_ATENDIMENTO"
  );

  const recoveryNow = new Date("2026-07-23T15:00:00Z");
  const recoveredAt = new Date(recoveryNow.getTime() - (20 * minute));
  const recoveredBuffered = [];
  const recoveredManager = new ConversationManager({
    persist: false,
    scheduleTimers: false,
    clock: () => recoveryNow.getTime(),
  });
  const recoveredBusinessHours = {
    clock: () => recoveryNow,
    recordAnalystMessage: () => {},
    isOpen: () => true,
  };
  const recoveredHandler = createMessagesUpsertHandler(
    recoveredManager,
    { push: (userId, text) => recoveredBuffered.push({ userId, text }) },
    new BotMessageTracker(),
    async () => {},
    recoveredBusinessHours
  );
  const recoveryGate = new HistoryReconciliationGate(recoveredHandler, {
    timeoutMs: 1000,
  });
  const recoveredConversation = "historical-analyst-before-user@s.whatsapp.net";
  recoveryGate.begin(1);
  recoveryGate.hold(userMessage(
    recoveredConversation,
    "Qual operadora?",
    "USER_AFTER_RECONNECT"
  ));
  await recoveredHandler({
    type: "append",
    messages: [{
      key: { remoteJid: recoveredConversation, fromMe: true, id: "ANALYST_BEFORE_RESTART" },
      messageTimestamp: recoveredAt.getTime() / 1000,
      message: { conversation: "A operadora deve analisar seu caso." },
    }],
  });
  await recoveryGate.release("history_complete");
  assert(
    recoveredManager.getStatus(recoveredConversation) === STATUS.EM_ATENDIMENTO,
    "histórico recente da analista restaura a trava antes de liberar a colaboradora"
  );
  assert(
    recoveredManager.sessions.get(recoveredConversation).lastAnalystMessageAt
      === recoveredAt.getTime(),
    "contador restaurado começa no horário real da resposta da analista"
  );
  assert(
    recoveredBuffered.length === 0,
    "mensagem recebida durante a reconexão não aciona o bot após intervenção humana"
  );
  recoveryGate.stop();

  const user15 = "scenario1@s.whatsapp.net";
  manager.recordAnalystResponse(user15);
  now += 15 * minute;
  await handler(userMessage(user15, "Ainda preciso de ajuda", "SCENARIO_1"));
  assert(
    manager.getStatus(user15) === STATUS.EM_ATENDIMENTO,
    "cenário 1: aos 15 minutos o atendimento continua EM_ATENDIMENTO"
  );
  assert(
    !buffered.some((item) => item.userId === user15),
    "cenário 1: o bot permanece em silêncio"
  );

  const user241 = "scenario2@s.whatsapp.net";
  manager.recordAnalystResponse(user241);
  now += 241 * minute;
  await handler(userMessage(user241, "Meu VA não caiu", "SCENARIO_2"));
  assert(
    manager.getStatus(user241) === STATUS.NORMAL,
    "cenário 2: após 4 horas o atendimento é finalizado e volta a NORMAL"
  );
  assert(resetCalls.includes(user241), "cenário 2: contexto humano do Python é liberado");
  assert(
    buffered.some((item) => item.userId === user241 && item.text === "Meu VA não caiu"),
    "cenário 2: a nova mensagem segue normalmente para o buffer"
  );

  const userReset = "scenario3@s.whatsapp.net";
  manager.recordAnalystResponse(userReset);
  const firstReplyAt = now;
  now = firstReplyAt + (18 * minute);
  manager.recordAnalystResponse(userReset);
  const secondReplyAt = now;
  now = firstReplyAt + (241 * minute);
  assert(
    !(await manager.finalizeExpired(userReset)),
    "cenário 3: o prazo original não encerra após uma nova resposta do analista"
  );
  assert(manager.getStatus(userReset) === STATUS.EM_ATENDIMENTO, "cenário 3: contador foi reiniciado");
  now = secondReplyAt + (240 * minute);
  assert(await manager.finalizeExpired(userReset), "cenário 3: encerra 4 horas após a última resposta");

  const userNewConversation = "scenario4@s.whatsapp.net";
  manager.recordAnalystResponse(userNewConversation);
  now += 241 * minute;
  await manager.finalizeExpired(userNewConversation);
  assert(
    manager.getStatus(userNewConversation) === STATUS.NORMAL,
    "cenário 4: estado inicial da conversa seguinte é NORMAL"
  );
  await handler(userMessage(userNewConversation, "Quero alterar meu VT", "SCENARIO_4"));
  assert(
    buffered.some((item) => (
      item.userId === userNewConversation && item.text === "Quero alterar meu VT"
    )),
    "cenário 4: o bot funciona normalmente na conversa seguinte"
  );

  const acknowledgementUser = "acknowledgement@s.whatsapp.net";
  manager.recordAnalystResponse(acknowledgementUser);
  await handler(userMessage(acknowledgementUser, "Muito obrigada!", "ACK_1"));
  assert(
    manager.sessions.get(acknowledgementUser).closeCandidateAt === now,
    "agradecimento exato marca a conversa como candidata a encerramento"
  );
  now += 2 * minute;
  assert(
    !(await manager.finalizeExpired(acknowledgementUser)),
    "candidata permanece aberta antes do prazo curto configurado"
  );
  now += minute;
  assert(
    await manager.finalizeExpired(acknowledgementUser),
    "candidata encerra após o prazo curto sem novas mensagens"
  );

  const cancelledCandidate = "acknowledgement-cancelled@s.whatsapp.net";
  manager.recordAnalystResponse(cancelledCandidate);
  await handler(userMessage(cancelledCandidate, "Valeu", "ACK_2"));
  now += minute;
  await handler(userMessage(cancelledCandidate, "Mas ainda tenho outra dúvida", "ACK_3"));
  assert(
    manager.sessions.get(cancelledCandidate).closeCandidateAt === null,
    "nova mensagem cancela o encerramento curto sugerido pelo agradecimento"
  );
  now += 3 * minute;
  assert(
    !(await manager.finalizeExpired(cancelledCandidate)),
    "cancelamento preserva o prazo normal contado da última resposta do analista"
  );

  console.log("\nTestes de encerramento automático concluídos.");
}

main().catch((error) => {
  console.error(`FALHOU: ${error.message}`);
  process.exitCode = 1;
});
