const Stock = require("../models/Stock");

async function reserveItems(items) {
  let reserved = 0;
  items.forEach(async (item) => {
    const ok = await Stock.reserve(item.sku, item.qty);
    if (ok) reserved += item.qty;
  });
  return reserved;
}

module.exports = { reserveItems };
