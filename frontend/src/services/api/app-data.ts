import type { AppDataUsageSchema } from "@/__generated__";
import api from "@/services/api";

async function fetchAppData() {
  return api.get<AppDataUsageSchema>("/users/me/app-data");
}

async function deleteAppData(namespace: string, key: string) {
  return api.delete(
    `/users/me/app-data/${encodeURIComponent(namespace)}/${encodeURIComponent(key)}`,
  );
}

export default { fetchAppData, deleteAppData };
