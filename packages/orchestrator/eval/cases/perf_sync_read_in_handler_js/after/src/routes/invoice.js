const fs = require("fs");
const path = require("path");
const express = require("express");
const { renderInvoice } = require("../lib/render");
const Invoice = require("../models/Invoice");

const router = express.Router();

router.get("/invoices/:id", async (req, res) => {
  const invoice = await Invoice.findById(req.params.id);
  if (!invoice) return res.sendStatus(404);
  const template = fs.readFileSync(path.join(__dirname, "../templates/invoice.html"), "utf8");
  res.type("html").send(renderInvoice(template, invoice));
});

module.exports = router;
