const mongoose = require("mongoose");

const orderSchema = new mongoose.Schema(
  {
    number: { type: String, required: true, unique: true },
    total: { type: Number, required: true },
    status: { type: String, enum: ["pending", "paid", "shipped"], default: "pending" },
  },
  { timestamps: true }
);

module.exports = mongoose.model("Order", orderSchema);
