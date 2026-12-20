import { isAxiosError } from "axios";
import type { UserIdentitySchema } from "@/__generated__";
import api from "@/services/api";

/** The caller's identity for a platform, or null when they have none. */
async function getIdentity(platformId: number) {
  try {
    const { data } = await api.get<UserIdentitySchema>(
      `/platforms/${platformId}/identity`,
    );
    return data;
  } catch (err) {
    if (isAxiosError(err) && err.response?.status === 404) return null;
    throw err;
  }
}

async function uploadIdentity(platformId: number, file: File) {
  const formData = new FormData();
  formData.append("file", file);
  const { data } = await api.put<UserIdentitySchema>(
    `/platforms/${platformId}/identity`,
    formData,
    { headers: { "Content-Type": "multipart/form-data" } },
  );
  return data;
}

async function deleteIdentity(platformId: number) {
  await api.delete(`/platforms/${platformId}/identity`);
}

function contentUrl(platformId: number) {
  return `/api/platforms/${platformId}/identity/content`;
}

export default { getIdentity, uploadIdentity, deleteIdentity, contentUrl };
