const FREE_SHIPPING_MIN = 50;
const FLAT_RATE = 4.99;

function shippingCost(cart) {
  const subtotal = cart.items.reduce((sum, item) => sum + item.price * item.qty, 0);
  if (cart.items.length === 0) {
    return 0;
  }
  if (subtotal < FREE_SHIPPING_MIN) {
    return 0;
  }
  return FLAT_RATE;
}

module.exports = { shippingCost, FREE_SHIPPING_MIN };
