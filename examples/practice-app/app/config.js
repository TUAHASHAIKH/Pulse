function loadConfig(env = process.env) {
  return { port: Number(env.PORT || 4000) };
}

module.exports = { loadConfig };
