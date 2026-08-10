const path = require("path");

const projectRoot = __dirname;

module.exports = {
  apps: [
    {
      name: "agente-beneficios",
      cwd: projectRoot,
      // Caminho relativo evita que o PM2 transforme caminhos contendo espaços
      // e parênteses em `/usr/bin/bash -c ...` e depois tente interpretar o
      // binário Bash como JavaScript. O cwd acima continua sendo a raiz.
      script: path.join("node", "bot.js"),
      interpreter: process.execPath,
      exec_mode: "fork",
      instances: 1,
      autorestart: true,
      watch: false,
      restart_delay: 5000,
      exp_backoff_restart_delay: 100,
      min_uptime: "10s",
      max_restarts: 20,
      max_memory_restart: "500M",
      kill_timeout: 15000,
      time: true,
      merge_logs: true,
      out_file: path.join(projectRoot, "logs", "pm2-out.log"),
      error_file: path.join(projectRoot, "logs", "pm2-error.log"),
      env: {
        NODE_ENV: "production",
        AGENTE_ENV: "production",
      },
    },
  ],
};
