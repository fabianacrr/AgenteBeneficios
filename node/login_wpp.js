/**
 * login_wpp.js
 * ------------
 * Responsável exclusivamente pela autenticação com o WhatsApp via Baileys:
 * carrega/persiste as credenciais de sessão (multi-file auth state) e expõe
 * um helper para criar o socket já conectado. Mantido separado de bot.js
 * para que a lógica de autenticação possa evoluir (ex.: trocar para Postgres
 * auth state) sem tocar na lógica de conversa.
 */
const path = require("path");
const {
  default: makeWASocket,
  useMultiFileAuthState,
  fetchLatestBaileysVersion,
  DisconnectReason,
} = require("@whiskeysockets/baileys");
const qrcode = require("qrcode-terminal");
const pino = require("pino");
const config = require("./config");

const AUTH_DIR = path.join(config.PROJECT_ROOT, "node", ".auth_session");

/**
 * Cria e conecta um socket Baileys, exibindo o QR Code no terminal na
 * primeira execução. Reconecta automaticamente em caso de queda, exceto
 * quando o usuário faz logout explícito pelo próprio WhatsApp.
 *
 * @param {(sock: import("@whiskeysockets/baileys").WASocket) => void} onReady
 *   Callback chamado toda vez que o socket termina de (re)conectar.
 */
async function connectToWhatsApp(onReady) {
  const { state, saveCreds } = await useMultiFileAuthState(AUTH_DIR);
  const { version } = await fetchLatestBaileysVersion();

  const sock = makeWASocket({
    version,
    auth: state,
    logger: pino({ level: "silent" }),
    printQRInTerminal: false, // exibimos manualmente via qrcode-terminal abaixo
  });

  sock.ev.on("creds.update", saveCreds);

  sock.ev.on("connection.update", (update) => {
    const { connection, lastDisconnect, qr } = update;

    if (qr) {
      console.log("\n[AgenteBeneficios] Escaneie o QR Code abaixo com o WhatsApp:\n");
      qrcode.generate(qr, { small: true });
    }

    if (connection === "open") {
      console.log("[AgenteBeneficios] Conectado ao WhatsApp com sucesso.");
      onReady(sock);
    }

    if (connection === "close") {
      const statusCode = lastDisconnect?.error?.output?.statusCode;
      const shouldReconnect = statusCode !== DisconnectReason.loggedOut;
      console.log(`[AgenteBeneficios] Conexão encerrada (código ${statusCode}). Reconectar? ${shouldReconnect}`);
      if (shouldReconnect) {
        connectToWhatsApp(onReady);
      } else {
        console.log("[AgenteBeneficios] Sessão encerrada (logout). Apague node/.auth_session para gerar um novo QR Code.");
      }
    }
  });

  return sock;
}

module.exports = { connectToWhatsApp };
