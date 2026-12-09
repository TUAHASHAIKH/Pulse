export function formatPrice(cents) {
  const dollars = (cents / 100).toFixed(2);
  if (cents < 0) {
    return `-$${Math.abs(dollars)}`;
  return `$${dollars}`;
}
