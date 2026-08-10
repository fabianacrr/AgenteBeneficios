const { BusinessHoursService } = require("../business_hours");

function assert(condition, message) {
  if (!condition) throw new Error(message);
  console.log(`OK: ${message}`);
}

function localDate(value) {
  return new Date(value);
}

async function main() {
  let now = localDate("2026-07-20T10:59:00Z"); // segunda, 07:59 em Recife
  const service = new BusinessHoursService({
    persist: false,
    clock: () => now,
    timezone: "America/Recife",
    startTime: "08:00",
    endTime: "18:00",
  });

  assert(!service.isOpen(), "07:59 fica fora do expediente");
  now = localDate("2026-07-20T11:00:00Z");
  assert(service.isOpen(), "08:00 inicia o expediente");
  now = localDate("2026-07-20T21:00:00Z");
  assert(service.isOpen(), "18:00 ainda pertence ao expediente");
  now = localDate("2026-07-20T21:01:00Z");
  assert(!service.isOpen(), "18:01 fica fora do expediente");
  now = localDate("2026-07-25T15:00:00Z");
  assert(!service.isOpen(), "sábado fica fora do expediente");

  now = localDate("2026-07-20T22:00:00Z");
  const first = service.recordUserMessage("user-1", "Oi", "m1");
  const second = service.recordUserMessage("user-1", "Meu VA não caiu", "m2");
  assert(first.shouldNotify, "primeira mensagem noturna solicita aviso");
  assert(!second.shouldNotify, "demais mensagens da mesma noite não repetem aviso");

  const aliasPhone = "5581999999999@s.whatsapp.net";
  const aliasLid = "123456789@lid";
  const aliasService = new BusinessHoursService({
    persist: false,
    clock: () => now,
    timezone: "America/Recife",
    startTime: "08:00",
    endTime: "18:00",
  });
  const aliasFirst = aliasService.recordUserMessage(
    aliasPhone,
    "Mensagem pelo número",
    "alias-1"
  );
  assert(aliasFirst.shouldNotify, "primeiro formato do JID solicita aviso");
  aliasService.linkUserAliases(aliasLid, [aliasPhone]);
  const aliasSecond = aliasService.recordUserMessage(
    aliasLid,
    "Mensagem pelo LID",
    "alias-2"
  );
  assert(
    !aliasSecond.shouldNotify,
    "mudança de número para LID preserva o aviso já enviado"
  );

  now = localDate("2026-07-21T11:00:00Z");
  const pending = service.takePendingForUser("user-1");
  assert(pending.text === "Oi\nMeu VA não caiu", "fila matinal preserva todas as mensagens consolidadas");

  now = localDate("2026-07-21T22:00:00Z");
  service.recordUserMessage("user-2", "Preciso de ajuda", "m3");
  service.recordAnalystMessage("user-2");
  now = localDate("2026-07-22T11:00:00Z");
  let processed = 0;
  await service.processPending(async () => { processed += 1; });
  assert(processed === 0, "fila ignora conversa cuja última mensagem foi do analista");

  now = localDate("2026-07-22T22:00:00Z");
  service.recordUserMessage("user-3", "Primeira dúvida", "m4");
  service.recordAnalystMessage("user-3");
  service.recordUserMessage("user-3", "Ainda preciso de ajuda", "m5");
  now = localDate("2026-07-23T11:00:00Z");
  const morning = [];
  await service.processPending(async (item) => morning.push(item));
  assert(morning.length === 1, "fila processa quando a última mensagem volta a ser do colaborador");
  assert(morning[0].text.endsWith("Ainda preciso de ajuda"), "fila entrega a dúvida pendente mais recente");

  console.log("\nTestes de horário comercial concluídos.");
}

main().catch((error) => {
  console.error(`FALHOU: ${error.message}`);
  process.exitCode = 1;
});
