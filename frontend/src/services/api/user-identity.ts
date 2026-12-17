import type { UserIdentitySchema } from "@/__generated__";
import api from "@/services/api";

async function getUserIdentities({ platformId }: { platformId: number }) {
  return api.get<UserIdentitySchema[]>("/user_identities", {
    params: { platform_id: platformId },
  });
}

async function uploadUserIdentity({
  platformId,
  file,
}: {
  platformId: number;
  file: File;
}) {
  const formData = new FormData();
  formData.append("file", file);
  const { data } = await api.post<UserIdentitySchema>(
    "/user_identities",
    formData,
    {
      headers: { "Content-Type": "multipart/form-data" },
      params: { platform_id: platformId },
    },
  );
  return data;
}

async function deleteUserIdentity(id: number) {
  return api.delete<void>(`/user_identities/${id}`);
}

export default {
  getUserIdentities,
  uploadUserIdentity,
  deleteUserIdentity,
};
