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
 * Na primeira execução, um QR Code será exibido no terminal — escaneie com
 * o WhatsApp (Aparelhos conectados > Conectar um aparelho).
 */
const { connectToWhatsApp } = require("./login_wpp");
const { MessageBuffer } = require("./message_buffer");
const { ConversationManager } = require("./conversation_manager");
const { askEngine } = require("./python_bridge");

function extractUserId(msg) {
  return msg.key.remoteJid;
}

function extractText(msg) {
  const m = msg.message;
  if (!m) return "";
  return (
    m.conversation ||
    m.extendedTextMessage?.text ||
    m.imageMessage?.caption ||
    m.videoMessage?.caption ||
    ""
  );
}

async function main() {
  const conversationManager = new ConversationManager();

  let sock; // definido após a conexão, referenciado pelo message buffer abaixo

  const messageBuffer = new MessageBuffer(async (userId, joinedText) => {
    if (!joinedText) return;

    conversationManager.markProcessing(userId);
    try {
      await sock.sendPresenceUpdate("composing", userId);
      const engineResponse = await askEngine(userId, joinedText);
      await sock.sendMessage(userId, { text: engineResponse.text });
      conversationManager.markDone(userId, engineResponse.fallback);
    } catch (err) {
      console.error(`[bot] Erro ao processar mensagem de ${userId}:`, err);
      conversationManager.markDone(userId, true);
    }
  });

  sock = await connectToWhatsApp((connectedSock) => {
    sock = connectedSock;
  });

  sock.ev.on("messages.upsert", async ({ messages, type }) => {
    if (type !== "notify") return;
  console.log("\n==============================");
  console.log("EVENTO:", type);
  console.log("==============================");

    for (const msg of messages) {
      console.log("Mensagem recebida!");
      console.log(JSON.stringify(msg, null, 2));
      console.log("Mensagem chegou!");
      console.log(JSON.stringify(msg, null, 2));
      if (!msg.message || msg.key.fromMe) continue;
      // ignora mensagens de grupo — o AgenteBeneficios atende apenas em conversas 1:1
      if (msg.key.remoteJid?.endsWith("@g.us")) continue;

      const userId = extractUserId(msg);
      const text = extractText(msg);
      console.log("Texto:", text);
      if (!text) continue;

      if (conversationManager.isBusy(userId)) {
        // enquanto o bot já está processando uma resposta para este usuário,
        // a mensagem ainda entra no buffer normalmente (será unida à
        // próxima leva), evitando processamento concorrente duplicado.
      }

      messageBuffer.push(userId, text);
      console.log("Enviado para o buffer");
    }
  });

  console.log("[AgenteBeneficios] Bot iniciado. Aguardando mensagens...");
}

main().catch((err) => {
  console.error("[AgenteBeneficios] Erro fatal ao iniciar o bot:", err);
  process.exit(1);
});
