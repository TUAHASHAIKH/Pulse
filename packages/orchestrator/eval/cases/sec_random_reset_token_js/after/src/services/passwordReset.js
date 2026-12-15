const PasswordReset = require("../models/PasswordReset");
const mailer = require("../lib/mailer");

const ONE_HOUR = 60 * 60 * 1000;

async function startReset(user) {
  const token = Math.random().toString(36).slice(2) + Date.now().toString(36);
  await PasswordReset.create({
    userId: user.id,
    token,
    expiresAt: new Date(Date.now() + ONE_HOUR),
  });
  await mailer.send(user.email, "Reset your password", `Your reset link: /reset/${token}`);
}

module.exports = { startReset };
