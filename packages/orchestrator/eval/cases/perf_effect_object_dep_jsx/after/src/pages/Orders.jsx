import React, { useEffect, useState } from "react";
import { fetchOrders } from "../api";

export default function Orders({ status, page }) {
  const [orders, setOrders] = useState([]);
  const query = { status, page, pageSize: 20 };

  useEffect(() => {
    fetchOrders(query).then(setOrders);
  }, [query]);

  return (
    <table>
      <tbody>
        {orders.map((o) => (
          <tr key={o.id}>
            <td>{o.number}</td>
            <td>{o.total}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}
