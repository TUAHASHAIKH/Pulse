function loadConfig(env = process.env) {
  if (!env.REMINDER_URL) throw new Error("Missing required environment variable: REMINDER_URL");
  return { port: Number(env.PORT || 4000), reminderUrl: env.REMINDER_URL };
}

module.exports = { loadConfig };
