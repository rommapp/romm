import type { AppDataUsageSchema } from "@/__generated__";
import api from "@/app/services/api";

// Mirrors APP_DATA_NAME_PATTERN in the backend, which rejects any other name with a 422.
export const APP_DATA_NAME_RE = /^[a-z0-9][a-z0-9._-]*$/;
export const APP_DATA_NAMESPACE_MAX_LENGTH = 64;
export const APP_DATA_KEY_MAX_LENGTH = 128;
// The namespace that holds one console identity per platform, keyed by platform slug.
export const IDENTITY_NAMESPACE = "identity";

function valueUrl(namespace: string, key: string): string {
  return `/users/me/appdata/${encodeURIComponent(namespace)}/${encodeURIComponent(key)}`;
}

async function fetchAppData() {
  return api.get<AppDataUsageSchema>("/users/me/appdata");
}

async function fetchAppDataValue(namespace: string, key: string) {
  return api.get<Blob>(valueUrl(namespace, key), { responseType: "blob" });
}

async function putAppData(namespace: string, key: string, file: Blob) {
  return api.put(valueUrl(namespace, key), file, {
    headers: { "Content-Type": "application/octet-stream" },
  });
}

async function deleteAppData(namespace: string, key: string) {
  return api.delete(valueUrl(namespace, key));
}

export default { fetchAppData, fetchAppDataValue, putAppData, deleteAppData };
