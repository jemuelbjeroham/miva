/** Dashboard layout kept in this browser. Swap for a backend-backed store (per signed-in user) later. */
import type { LayoutStore, StoredLayout } from "./ports";

export class LocalLayoutStore implements LayoutStore {
  constructor(
    private readonly key = "miva.sre.layout.v1",
    private readonly storage: Pick<Storage, "getItem" | "setItem"> | null = safeStorage(),
  ) {}

  async load(): Promise<StoredLayout | null> {
    try {
      const raw = this.storage?.getItem(this.key);
      if (!raw) return null;
      const parsed = JSON.parse(raw) as StoredLayout;
      return parsed?.version === 1 && Array.isArray(parsed.widgets) ? parsed : null;
    } catch {
      return null;
    }
  }

  async save(layout: StoredLayout): Promise<void> {
    try {
      this.storage?.setItem(this.key, JSON.stringify(layout));
    } catch {
      /* storage full or blocked: the layout just isn't remembered */
    }
  }
}

function safeStorage(): Storage | null {
  try {
    return typeof localStorage === "undefined" ? null : localStorage;
  } catch {
    return null;
  }
}
