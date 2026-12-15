export interface Address {
  name: string;
  street: string;
  city: string;
  postcode: string;
  country: string;
}

export function validateShipping(a: Address): string[] {
  const errors: string[] = [];
  if (!a.name.trim()) errors.push("name is required");
  if (!a.street.trim()) errors.push("street is required");
  if (!a.city.trim()) errors.push("city is required");
  if (!/^[A-Z0-9 -]{3,10}$/i.test(a.postcode)) errors.push("postcode is invalid");
  if (a.country.length !== 2) errors.push("country must be a 2-letter code");
  return errors;
}
