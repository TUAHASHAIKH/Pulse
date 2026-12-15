import { findAccount, moveFunds } from "../db/accounts";

export class TransferError extends Error {}

export async function transfer(fromId: string, toId: string, amount: number): Promise<void> {
  if (amount <= 0) {
    throw new TransferError("amount must be positive");
  }
  const target = findAccount(toId);
  if (!target) {
    throw new TransferError(`account ${toId} does not exist`);
  }
  await moveFunds(fromId, toId, amount);
}
