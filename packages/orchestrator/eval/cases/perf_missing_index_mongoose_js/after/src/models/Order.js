const mongoose = require("mongoose");

const orderSchema = new mongoose.Schema(
  {
    number: { type: String, required: true, unique: true },
    customerEmail: { type: String, required: true },
    total: { type: Number, required: true },
    status: { type: String, enum: ["pending", "paid", "shipped"], default: "pending" },
  },
  { timestamps: true }
);

orderSchema.statics.findForCustomer = function (email) {
  return this.find({ customerEmail: email.toLowerCase() }).sort({ createdAt: -1 });
};

module.exports = mongoose.model("Order", orderSchema);
