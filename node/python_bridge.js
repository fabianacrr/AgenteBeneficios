/**
 * python_bridge.js
 * -----------------
 * Ponte entre o Node.js e o motor de busca em Python. Chama
 * python/cli_respond.py como subprocesso, passando o ID do usuário e a
 * mensagem já unificada pelo Message Buffer, e retorna a resposta (JSON)
 * já processada pelo motor (normalização, ranking, contexto, fallback...).
 *
 * Mantido propositalmente simples (um processo Python por mensagem) para
 * não adicionar complexidade operacional agora. Para volumes maiores de
 * mensagens, o mesmo cli_respond.py pode ser reaproveitado atrás de um
 * pequeno servidor HTTP em Python sem exigir nenhuma mudança no motor.
 */
const { execFile } = require("child_process");
const path = require("path");
const config = require("./config");

const PYTHON_BIN = process.env.PYTHON_BIN || "python3";
const CLI_SCRIPT = path.join(config.PROJECT_ROOT, "python", "cli_respond.py");

/**
 * @param {string} userId
 * @param {string} message
 * @returns {Promise<{text: string, matched: boolean, confidence: number, fallback: boolean, urgent: boolean}>}
 */
function askEngine(userId, message) {
  return new Promise((resolve, reject) => {
    console.log("Chamando Python...");
    console.log(CLI_SCRIPT);
    console.log(message);
    execFile(
      PYTHON_BIN,
      [CLI_SCRIPT, userId, message],
      { cwd: config.PROJECT_ROOT, timeout: 30000, maxBuffer: 1024 * 1024 },
      (error, stdout, stderr) => {
        if (error) {
          console.error("[python_bridge] Falha ao chamar o motor Python:", stderr || error.message);
          resolve({
            text: "Estou com uma instabilidade momentânea. Sua mensagem foi registrada e a Equipe de Benefícios irá te responder em breve.",
            matched: false,
            confidence: 0,
            fallback: true,
            urgent: false,
          });
          return;
        }
        try {
          const parsed = JSON.parse(stdout.trim());
          console.log("Resposta Python:");
          console.log(parsed);
          resolve(parsed);
        } catch (parseErr) {
          console.error("[python_bridge] Resposta inválida do motor Python:", stdout);
          reject(parseErr);
        }
      }
    );
  });
}

module.exports = { askEngine };
