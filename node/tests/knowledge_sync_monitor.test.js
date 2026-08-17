const { KnowledgeSyncMonitor } = require("../knowledge_sync_monitor");

function assert(condition, message) {
  if (!condition) throw new Error(message);
  console.log(`OK: ${message}`);
}

async function main() {
  const events = [];
  let release;
  let calls = 0;
  const monitor = new KnowledgeSyncMonitor({
    enabled: true,
    intervalMs: 10_000,
    logger: {
      info: (event) => events.push(event),
      warn: (event) => events.push(event),
      error: (event) => events.push(event),
    },
    runner: () => {
      calls += 1;
      return new Promise((resolve) => { release = resolve; });
    },
  });

  const first = monitor.checkNow();
  const overlapping = await monitor.checkNow();
  assert(overlapping.status === "already_running", "polling não executa duas sincronizações ao mesmo tempo");
  assert(calls === 1, "somente um processo de sincronização é iniciado");
  release({ ok: true, status: "unchanged" });
  const result = await first;
  assert(result.status === "unchanged", "resultado do worker é preservado");
  assert(events.includes("knowledge_sync_check_finished"), "resultado da sincronização é registrado");

  monitor.start();
  assert(monitor.getStats().timerActive === true, "monitor periódico é iniciado");
  monitor.stop();
  assert(monitor.getStats().timerActive === false, "monitor periódico é encerrado no shutdown");
}

main().catch((error) => {
  console.error(`FALHOU: ${error.stack || error.message}`);
  process.exitCode = 1;
});
