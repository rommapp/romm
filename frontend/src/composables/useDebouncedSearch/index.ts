import { useDebounceFn } from "@vueuse/core";
import { onScopeDispose, type Ref, ref, watch } from "vue";

export interface DebouncedSearchOptions {
  delayMs?: number;
  /** Shorter terms count as no search, so the box keeps them without querying. */
  minLength?: number;
}

/** A search box bound to a store term, debounced one way and immediate the
 *  other, so a term set by navigation shows up in the box. */
export function useDebouncedSearch(
  term: Ref<string | null>,
  { delayMs = 300, minLength = 1 }: DebouncedSearchOptions = {},
) {
  const input = ref(term.value ?? "");

  function normalize(value: string): string {
    const trimmed = value.trim();
    return trimmed.length >= minLength ? trimmed : "";
  }

  function apply(value: string): boolean {
    const normalized = normalize(value);
    if (normalized === (term.value ?? "")) return false;
    term.value = normalized || null;
    return true;
  }

  const commit = useDebounceFn(apply, delayMs);

  function setSearch(value: string) {
    input.value = value;
    void commit(value);
  }

  /** Commits the box without waiting. Returns whether the term changed. */
  function flush(): boolean {
    commit.cancel();
    return apply(input.value);
  }

  watch(term, (value) => {
    if (normalize(input.value) === (value ?? "")) return;
    // A keystroke still waiting would overwrite the term just navigated to.
    commit.cancel();
    input.value = value ?? "";
  });

  onScopeDispose(commit.cancel);

  return { input, setSearch, flush };
}
