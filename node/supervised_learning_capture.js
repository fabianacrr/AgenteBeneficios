const fs = require("fs");
const path = require("path");
const config = require("./config");
const { operationalLogger } = require("./operational_logger");

class SupervisedLearningCapture {
  constructor(options = {}) {
    this.enabled = options.enabled
      ?? config.get("feature_flags.supervised_learning", true);
    this.file = options.file || config.resolvePath(
      config.get("paths.supervised_suggestions_file")
    );
    this.pending = new Map();
    if (this.enabled) fs.mkdirSync(path.dirname(this.file), { recursive: true });
  }

  _append(record) {
    if (!this.enabled) return;
    fs.appendFileSync(this.file, `${JSON.stringify(record)}\n`, "utf8");
  }

  recordHandoff(userId, question, engineResponse, correlationId) {
    if (!this.enabled) return;
    const entry = {
      question: String(question || "").trim(),
      categorySuggested: engineResponse?.category || null,
      candidateCode: engineResponse?.candidate_code || null,
      correlationId: correlationId || engineResponse?.correlation_id || null,
      recordedAt: new Date().toISOString(),
    };
    this.pending.set(userId, entry);
    this._append({
      event: "human_handoff_registered",
      timestamp: entry.recordedAt,
      user_id: userId,
      question: entry.question,
      category_suggested: entry.categorySuggested,
      candidate_code: entry.candidateCode,
      correlation_id: entry.correlationId,
      knowledge_type: "specific_case_evidence",
      eligible_for_automatic_publish: false,
    });
  }

  recordAnalystAnswer(userId, answer, metadata = {}) {
    if (!this.enabled) return false;
    const pending = this.pending.get(userId);
    const cleanAnswer = String(answer || "").trim();
    if (!pending || !cleanAnswer) return false;
    const timestamp = new Date().toISOString();
    this._append({
      event: "human_answer_suggestion",
      timestamp,
      user_id: userId,
      question: pending.question,
      analyst_answer: cleanAnswer,
      category_suggested: pending.categorySuggested,
      candidate_code: pending.candidateCode,
      analyst: metadata.analyst || "linked_whatsapp_analyst",
      analyst_message_id: metadata.messageId || null,
      correlation_id: pending.correlationId,
      knowledge_type: "specific_case_evidence",
      eligible_for_automatic_publish: false,
    });
    operationalLogger.info("supervised_learning_suggestion_captured", {
      userId,
      correlationId: pending.correlationId,
      analystMessageId: metadata.messageId || null,
    });
    return true;
  }
}

module.exports = { SupervisedLearningCapture };

