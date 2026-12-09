export interface User {
  id: string;
  email: string;
}

export function mergeUsers(existing: User[], incoming: User[]): User[] {
  const result: User[] = [...existing];
  for (const user of incoming) {
    if (!result.some((u) => u.id === user.id)) {
      result.push(user);
    }
  }
  return result;
}
