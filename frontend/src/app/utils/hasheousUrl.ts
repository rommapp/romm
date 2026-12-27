import storeConfig from "@/app/stores/config";

const PUBLIC_HASHEOUS_URL = "https://hasheous.org";

/** A game's page on the configured Hasheous server, which issued its ID. */
export function hasheousGameUrl(id: string | number): string {
  const origin = storeConfig().config.HASHEOUS_URL || PUBLIC_HASHEOUS_URL;
  return `${origin}/index.html?page=dataobjectdetail&type=game&id=${id}`;
}
