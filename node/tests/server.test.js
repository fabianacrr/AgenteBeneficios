const http = require("http");
const { createServer } = require("../server");

function request(port, pathname, options = {}) {
  return new Promise((resolve, reject) => {
    const payload = options.body ? JSON.stringify(options.body) : null;
    const req = http.request({
      hostname: "127.0.0.1",
      port,
      path: pathname,
      method: options.method || "GET",
      headers: payload ? {
        "Content-Type": "application/json",
        "Content-Length": Buffer.byteLength(payload),
      } : {},
    }, (res) => {
      let body = "";
      res.setEncoding("utf8");
      res.on("data", (chunk) => { body += chunk; });
      res.on("end", () => resolve({ status: res.statusCode, headers: res.headers, body }));
    });
    req.on("error", reject);
    if (payload) req.write(payload);
    req.end();
  });
}

function assert(condition, message) {
  if (!condition) throw new Error(message);
}

async function main() {
  const calls = [];
  const server = createServer(async (userId, text) => {
    calls.push({ userId, text });
    return { text: `Resposta para: ${text}`, matched: true, confidence: 1 };
  });

  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  const port = server.address().port;

  try {
    const page = await request(port, "/");
    assert(page.status === 200, "GET / deve servir o widget");
    assert(page.body.includes("Agente de Benefícios Magnum Tires"), "widget deve conter o título");

    const chat = await request(port, "/api/chat", {
      method: "POST",
      body: { userId: "web_teste", text: "  Como funciona o vale-transporte?  " },
    });
    const response = JSON.parse(chat.body);
    assert(chat.status === 200, "POST /api/chat deve responder com sucesso");
    assert(response.matched === true, "endpoint deve devolver o JSON do motor");
    assert(calls.length === 1, "endpoint deve chamar o motor uma vez");
    assert(calls[0].userId.startsWith("web_user_"), "endpoint deve isolar IDs de teste web");
    assert(calls[0].userId !== "web_teste", "endpoint não deve reutilizar o ID contaminado");
    assert(calls[0].text === "Como funciona o vale-transporte?", "endpoint deve limpar o texto");

    await request(port, "/api/chat", {
      method: "POST",
      body: { userId: "web_teste", text: "segunda pergunta" },
    });
    assert(calls[1].userId !== calls[0].userId, "cada chamada web deve receber um ID único");

    await request(port, "/api/chat", {
      method: "POST",
      body: { userId: "5511999999999", text: "mensagem externa" },
    });
    assert(calls[2].userId === "5511999999999", "IDs não web devem ser preservados");

    const invalid = await request(port, "/api/chat", {
      method: "POST",
      body: { userId: "web_teste", text: "" },
    });
    assert(invalid.status === 400, "endpoint deve rejeitar mensagem vazia");

    const missing = await request(port, "/arquivo-inexistente");
    assert(missing.status === 404, "arquivo inexistente deve retornar 404");
    console.log("OK: servidor web e endpoint /api/chat validados");
  } finally {
    await new Promise((resolve) => server.close(resolve));
  }
}

main().catch((error) => {
  console.error(`FALHOU: ${error.message}`);
  process.exitCode = 1;
});
