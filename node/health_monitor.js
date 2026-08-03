const config = require("./config");
const { operationalLogger } = require("./operational_logger");

class HealthMonitor {
  constructor(components, options = {}) {
    this.connection = components.connection;
    this.messageBuffer = components.messageBuffer;
    this.conversationManager = components.conversationManager;
    this.pythonBridge = components.pythonBridge;
    this.botMessageTracker = components.botMessageTracker;
    this.businessHours = components.businessHours;
    this.logger = options.logger || operationalLogger;
    this.enabled = options.enabled ?? config.get("health_monitor.enabled");
    this.intervalMs = (options.intervalSeconds
      || config.get("health_monitor.interval_seconds")) * 1000;
    this.staleProcessingMs = config.get("health_monitor.stale_processing_seconds") * 1000;
    this.sessionRetentionMs = config.get("health_monitor.normal_session_retention_minutes") * 60 * 1000;
    this.clock = options.clock || (() => Date.now());
    this.lastMessageReceivedAt = null;
    this.lastMessageSentAt = null;
    this.timer = null;
  }

  recordReceived() {
    this.lastMessageReceivedAt = this.clock();
  }

  recordSent() {
    this.lastMessageSentAt = this.clock();
  }

  tick() {
    const now = this.clock();
    const connection = this.connection?.getStats?.() || {};
    const buffer = this.messageBuffer?.getStats?.() || {};
    const conversations = this.conversationManager?.getStats?.() || {};
    const python = this.pythonBridge?.getStats?.() || {};
    const tracker = this.botMessageTracker?.getStats?.() || {};
    const businessHours = this.businessHours?.getStats?.() || {};
    const memory = process.memoryUsage();
    const recoveries = [];

    if (
      ["idle", "closed", "disconnected"].includes(connection.status)
      && !connection.reconnectScheduled
      && !connection.connecting
    ) {
      if (this.connection.requestReconnect("health_disconnected_without_retry")) {
        recoveries.push("socket_reconnect:retry_missing");
      }
    }
    const connectionStaleMs = config.get("whatsapp.connection_stale_after_seconds") * 1000;
    if (
      ["connecting", "qr"].includes(connection.status)
      && connection.lastConnectionUpdateAt
      && now - connection.lastConnectionUpdateAt >= connectionStaleMs
    ) {
      if (this.connection.requestReconnect("health_connection_stale")) {
        recoveries.push("socket_reconnect:connection_stale");
      }
    }
    if (connection.status === "open" && !this.connection?.getSocket?.()) {
      if (this.connection.requestReconnect("health_open_without_socket")) {
        recoveries.push("socket_reconnect:open_without_socket");
      }
    }
    if (connection.status === "open" && this.connection?.getSocket?.()) {
      Promise.resolve(this.connection.probeLiveness?.())
        .then((result) => {
          if (result?.reconnectRequested) {
            this.logger.warn("health_recovery", {
              recoveries: ["socket_reconnect:heartbeat_failed"],
            });
          }
        })
        .catch((error) => this.logger.error("health_heartbeat_error", { error }));
    }
    const listeners = connection.listenerCounts || {};
    if (
      connection.status === "open"
      && (listeners.messagesUpsert !== 1 || listeners.messagesReaction !== 1)
    ) {
      if (this.connection.requestReconnect("health_listener_mismatch")) {
        recoveries.push("socket_reconnect:listener_mismatch");
      }
    }
    const recoveredBuffers = this.messageBuffer?.recoverStale?.() || 0;
    if (recoveredBuffers) recoveries.push(`buffers_flushed:${recoveredBuffers}`);
    const recoveredConversations = this.conversationManager
      ?.recoverStaleProcessing?.(this.staleProcessingMs) || 0;
    if (recoveredConversations) {
      recoveries.push(`processing_states_reset:${recoveredConversations}`);
    }
    const prunedSessions = this.conversationManager
      ?.pruneInactiveNormal?.(this.sessionRetentionMs) || 0;
    if (prunedSessions) recoveries.push(`normal_sessions_pruned:${prunedSessions}`);
    const prunedTracker = this.botMessageTracker?.pruneExpired?.() || 0;
    if (prunedTracker) recoveries.push(`tracker_entries_pruned:${prunedTracker}`);

    const snapshot = {
      uptimeSeconds: Math.round(process.uptime()),
      socket: connection,
      memory: {
        rss: memory.rss,
        heapUsed: memory.heapUsed,
        heapTotal: memory.heapTotal,
        external: memory.external,
      },
      sinceLastMessageReceivedMs: this.lastMessageReceivedAt
        ? now - this.lastMessageReceivedAt
        : null,
      sinceLastMessageSentMs: this.lastMessageSentAt
        ? now - this.lastMessageSentAt
        : null,
      python,
      buffer,
      conversations,
      tracker,
      businessHours,
      activeHandles: typeof process._getActiveHandles === "function"
        ? process._getActiveHandles().length
        : null,
      timerCount: (connection.timerCount || 0) + (python.timerCount || 0)
        + (buffer.timerCount || 0) + (conversations.timerCount || 0)
        + (businessHours.timerCount || 0) + (this.timer ? 1 : 0),
      recoveries,
    };
    this.logger.info("health_snapshot", snapshot);
    if (recoveries.length) this.logger.warn("health_recovery", { recoveries });
    return snapshot;
  }

  start() {
    if (!this.enabled || this.timer) return;
    this.tick();
    this.timer = setInterval(() => {
      try {
        this.tick();
      } catch (error) {
        this.logger.error("health_monitor_error", { error });
      }
    }, this.intervalMs);
    this.timer.unref?.();
  }

  stop() {
    if (this.timer) clearInterval(this.timer);
    this.timer = null;
  }
}

module.exports = { HealthMonitor };
