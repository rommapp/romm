// The picker's games from the chosen collection, read again on open, on focus,
// every SWAP_REFRESH_MS while open and on `collection:updated` for it.
import { useEventListener, useIntervalFn } from "@vueuse/core";
import { isAxiosError } from "axios";
import { ref, watch, type Ref } from "vue";
import { useSocketEvent } from "@/composables/useSocketEvent";
import { useUserLocalStorage } from "@/composables/useUserLocalStorage";
import streamingApi, {
  type CollectionUpdated,
  type SwapCandidate,
} from "@/services/api/streaming";

export const SWAP_REFRESH_MS = 30_000;

interface Claim {
  platform: string;
  container: string | null;
  claimedAt: string | null;
}

export function useGameSwapCandidates(
  open: Ref<boolean>,
  claim: () => Claim | null,
) {
  const collectionId = useUserLocalStorage<number | null>(
    "romm:v2:stream:swap-collection",
    null,
    {
      // useStorage infers a serializer from the default, and null infers a string one.
      serializer: {
        read: (raw) => {
          const id = Number(raw);
          return Number.isInteger(id) && id > 0 ? id : null;
        },
        write: (id) => (id === null ? "" : String(id)),
      },
    },
  );
  const candidates = ref<SwapCandidate[]>([]);
  const loading = ref(false);
  const failed = ref(false);
  // The container answered 400: it cannot swap games, so retrying is pointless.
  const unsupported = ref(false);
  // Set on a 403 or 404: the host can no longer use the collection or the claim.
  // Retrying would get the same answer, so retries stop until something changes.
  const refused = ref(false);

  // Drops a late answer for a collection the host has since left.
  let generation = 0;
  let lastFetched: number | null = null;

  async function refresh(): Promise<void> {
    const held = claim();
    const id = collectionId.value;
    // Bumped on every call, so an answer still in flight is dropped once the
    // list is cleared or the collection changes.
    const mine = ++generation;
    if (!held || id === null) {
      candidates.value = [];
      loading.value = false;
      // An error from the collection just left does not apply to the next one.
      failed.value = false;
      lastFetched = null;
      return;
    }
    // The host must not be able to confirm a game from the collection just left,
    // and that collection's failure does not apply to this one.
    if (lastFetched !== id) {
      candidates.value = [];
      failed.value = false;
    }
    lastFetched = id;
    loading.value = true;
    try {
      const { data } = await streamingApi.swapCandidates(
        held.platform,
        id,
        held.container,
        held.claimedAt,
      );
      if (mine !== generation) return;
      candidates.value = data.candidates;
      failed.value = false;
      unsupported.value = false;
      refused.value = false;
    } catch (err) {
      if (mine !== generation) return;
      const status = isAxiosError(err) ? err.response?.status : undefined;
      if (status === 400) {
        candidates.value = [];
        unsupported.value = true;
        failed.value = false;
        return;
      }
      // The collection or the claim is no longer the host's: stop asking. The
      // picker decides whether to forget the collection.
      if (status === 403 || status === 404) {
        candidates.value = [];
        failed.value = false;
        refused.value = true;
        return;
      }
      failed.value = true;
    } finally {
      if (mine === generation) loading.value = false;
    }
  }

  // Opening the dialog or choosing another collection reads the list again.
  watch(
    [open, collectionId],
    ([isOpen], [wasOpen, oldId] = [false, undefined]) => {
      if (!isOpen) return;
      // A newly chosen collection may be accepted, so the refusal clears; a
      // forgotten one keeps it shown.
      const repicked =
        oldId !== collectionId.value && collectionId.value !== null;
      if (!wasOpen || repicked) refused.value = false;
      void refresh();
    },
    { immediate: true },
  );

  // After a refusal the focus and timer reads stop, since they would get the same
  // answer. Reopening or choosing another collection asks again.
  const mayRetry = () => open.value && !unsupported.value && !refused.value;

  useEventListener(window, "focus", () => {
    if (mayRetry()) void refresh();
  });

  useIntervalFn(() => {
    if (mayRetry() && !document.hidden) void refresh();
  }, SWAP_REFRESH_MS);

  useSocketEvent<CollectionUpdated>("collection:updated", (payload) => {
    if (open.value && payload.collection_id === collectionId.value) {
      void refresh();
    }
  });

  return {
    collectionId,
    candidates,
    loading,
    failed,
    unsupported,
    refused,
  };
}
