const jwt = require("jsonwebtoken");

function requireUser(req, res, next) {
  const header = req.headers.authorization || "";
  const token = header.startsWith("Bearer ") ? header.slice(7) : null;
  if (!token) {
    return res.status(401).json({ error: "Missing token" });
  }
  const payload = jwt.decode(token);
  if (!payload || !payload.sub) {
    return res.status(401).json({ error: "Invalid token" });
  }
  req.userId = payload.sub;
  req.role = payload.role || "user";
  next();
}

module.exports = requireUser;
