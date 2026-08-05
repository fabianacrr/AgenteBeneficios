/**
 * message_buffer.test.js
 * -----------------------
 * Teste simples (sem framework externo) do MessageBuffer: garante que
 * mensagens consecutivas do mesmo usuário são unidas em uma só antes do
 * flush, conforme exigido pela especificação.
 *
 * Uso:
 *   node node/tests/message_buffer.test.js
 */
const path = require("path");
process.env.NODE_PATH = path.join(__dirname, "..");

const { MessageBuffer } = require("../message_buffer");

function assert(condition, message) {
  if (!condition) {
    console.error(`FALHOU: ${message}`);
    process.exitCode = 1;
  } else {
    console.log(`OK: ${message}`);
  }
}

async function testJoinsConsecutiveMessages() {
  return new Promise((resolve) => {
    const buffer = new MessageBuffer(async (userId, joinedText) => {
      assert(userId === "user_1", "userId deve ser preservado no flush");
      assert(
        joinedText === "Oi\nMeu ticket\nNão caiu\nEsse mês",
        `mensagens devem ser unidas na ordem correta (obtido: "${joinedText}")`
      );
      resolve();
    });

    buffer.waitMs = 50; // acelera o teste
    buffer.push("user_1", "Oi");
    buffer.push("user_1", "Meu ticket");
    buffer.push("user_1", "Não caiu");
    buffer.push("user_1", "Esse mês");
  });
}

async function testMaxMessagesForcesFlush() {
  return new Promise((resolve) => {
    const buffer = new MessageBuffer(async (userId, joinedText) => {
      assert(joinedText.split("\n").length >= 3, "deve fazer flush ao atingir o máximo de mensagens do buffer");
      resolve();
    });
    buffer.waitMs = 5000; // não deve ser necessário esperar
    buffer.maxMessages = 3;
    buffer.push("user_2", "a");
    buffer.push("user_2", "b");
    buffer.push("user_2", "c"); // deve disparar o flush imediatamente
  });
}

async function testTakesMessagesThatArriveDuringProcessing() {
  const processed = [];
  let releaseFirst;
  const firstStarted = new Promise((resolve) => {
    releaseFirst = resolve;
  });
  const buffer = new MessageBuffer(async (_userId, joinedText) => {
    processed.push(joinedText);
    await firstStarted;
    const lateText = buffer.takePending("user_late");
    if (lateText) processed.push(lateText);
  });
  buffer.waitMs = 10;
  buffer.push("user_late", "Não é sobre mudança de plano");
  await new Promise((resolve) => setTimeout(resolve, 20));
  buffer.push("user_late", "Minha unidade não é afetada");
  releaseFirst();
  await new Promise((resolve) => setTimeout(resolve, 20));

  assert(
    processed.join("\n").includes("Minha unidade não é afetada"),
    "mensagem recebida durante o processamento deve ser recolhida antes do envio"
  );
  assert(
    buffer.getStats().pendingBuffers === 0,
    "buffer tardio recolhido não deve disparar uma segunda rodada"
  );
  buffer.stop();
}

async function testExpiredLateBufferDoesNotStartSecondPipeline() {
  const processed = [];
  let notifyStarted;
  let releaseProcessing;
  const started = new Promise((resolve) => { notifyStarted = resolve; });
  const release = new Promise((resolve) => { releaseProcessing = resolve; });
  const buffer = new MessageBuffer(async (userId, joinedText) => {
    processed.push(joinedText);
    if (processed.length !== 1) return;
    notifyStarted();
    await release;
    const lateText = buffer.takePending(userId);
    if (lateText) processed[0] = `${processed[0]}\n${lateText}`;
  });
  buffer.waitMs = 10;

  buffer.push("user_timer_race", "Entendido");
  await started;
  buffer.push("user_timer_race", "Obrigada!");
  // Deixa o segundo timer vencer enquanto o primeiro callback continua ativo.
  await new Promise((resolve) => setTimeout(resolve, 25));
  releaseProcessing();
  await new Promise((resolve) => setTimeout(resolve, 25));

  assert(
    processed.length === 1,
    "buffer tardio vencido durante processamento não deve abrir um segundo pipeline"
  );
  assert(
    processed[0] === "Entendido\nObrigada!",
    "mensagem tardia vencida deve continuar disponível para consolidação"
  );
  buffer.stop();
}

async function main() {
  await testJoinsConsecutiveMessages();
  await testMaxMessagesForcesFlush();
  await testTakesMessagesThatArriveDuringProcessing();
  await testExpiredLateBufferDoesNotStartSecondPipeline();
  console.log("\nTestes de message_buffer concluídos.");
}

main();
