import React, { useEffect, useState } from "react";
import { getPrice } from "../api";

export default function LivePrice({ symbol }) {
  const [price, setPrice] = useState(null);

  useEffect(() => {
    setInterval(async () => {
      setPrice(await getPrice(symbol));
    }, 2000);
  }, [symbol]);

  return <span className="price">{price === null ? "…" : price.toFixed(2)}</span>;
}
