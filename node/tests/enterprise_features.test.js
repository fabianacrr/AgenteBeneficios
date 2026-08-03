const assert = require("assert");
const fs = require("fs");
const os = require("os");
const path = require("path");

const { CorrelationRegistry } = require("../correlation_context");
const { SupervisedLearningCapture } = require("../supervised_learning_capture");

function ok(condition, message) {
  assert.ok(condition, message);
  console.log(`OK: ${message}`);
}

const registry = new CorrelationRegistry();
const first = registry.begin("user", "message-1");
const second = registry.begin("user", "message-2");
ok(first === second, "mensagens do mesmo buffer preservam o correlation_id");
registry.complete("user");
ok(registry.begin("user", "message-3") !== first, "novo atendimento recebe novo correlation_id");

const temporary = fs.mkdtempSync(path.join(os.tmpdir(), "agente-learning-"));
const captureFile = path.join(temporary, "suggestions.jsonl");
const capture = new SupervisedLearningCapture({ enabled: true, file: captureFile });
capture.recordHandoff("user", "Meu VA não caiu", {
  category: "vale_alimentacao",
  candidate_code: "VA002",
}, "correlation-test");
capture.recordAnalystAnswer("user", "A admissão deste colaborador foi após o fechamento.", {
  analyst: "Analista Teste",
  messageId: "manual-1",
});
const records = fs.readFileSync(captureFile, "utf8").trim().split("\n").map(JSON.parse);
const evidence = records.find((record) => record.event === "human_answer_suggestion");
ok(Boolean(evidence), "resposta humana é registrada como sugestão supervisionada");
ok(evidence.knowledge_type === "specific_case_evidence", "resposta específica é marcada como não oficial");
ok(evidence.eligible_for_automatic_publish === false, "resposta humana nunca pode ser publicada automaticamente");

console.log("\nTestes enterprise concluídos.");

