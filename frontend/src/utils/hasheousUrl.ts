import storeHeartbeat from "@/stores/heartbeat";

const PUBLIC_HASHEOUS_URL = "https://hasheous.org";

/** The page of a game or platform on the Hasheous server its ID came from. */
export function hasheousPageUrl(
  type: "game" | "platform",
  id: string | number,
): string {
  const origin =
    storeHeartbeat().value.METADATA_SOURCES.HASHEOUS_URL || PUBLIC_HASHEOUS_URL;
  return `${origin}/index.html?page=dataobjectdetail&type=${type}&id=${id}`;
}
