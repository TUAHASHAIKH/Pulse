const express = require("express");
const requireUser = require("../middleware/requireUser");
const requireAdmin = require("../middleware/requireAdmin");
const User = require("../models/User");

const router = express.Router();

router.get("/users", requireUser, requireAdmin, async (req, res) => {
  const users = await User.find({}, "email role createdAt").limit(100);
  res.json(users);
});

router.patch("/users/:id/role", requireUser, requireAdmin, async (req, res) => {
  await User.updateOne({ _id: req.params.id }, { role: String(req.body.role) });
  res.sendStatus(204);
});

router.delete("/users/:id", requireUser, async (req, res) => {
  await User.deleteOne({ _id: req.params.id });
  res.sendStatus(204);
});

module.exports = router;
