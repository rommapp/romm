import type { ClientTokenUpdatePayload } from "@/__generated__";
import api from "@/app/services/api";

// Mirrors CLIENT_TOKEN_NAME_MAX_LENGTH in backend/models/client_token.py.
export const CLIENT_TOKEN_NAME_MAX_LENGTH = 255;

// Mirrors DEVICE_EXCLUDED_SCOPES in backend/handler/auth/constants.py.
export const DEVICE_EXCLUDED_SCOPES: readonly string[] = [
  "users.read",
  "users.write",
];

export interface ClientTokenSchema {
  id: number;
  name: string;
  scopes: string[];
  enabled: boolean;
  expires_at: string | null;
  last_used_at: string | null;
  created_at: string;
  user_id: number;
  device_id?: string | null;
}

export interface ClientTokenCreateSchema extends ClientTokenSchema {
  raw_token: string;
}

export interface ClientTokenAdminSchema extends ClientTokenSchema {
  username: string;
  user_avatar_path: string;
  user_updated_at: string;
}

export interface ClientTokenPairSchema {
  code: string;
  expires_in: number;
}

async function createToken({
  name,
  scopes,
  expires_in,
}: {
  name: string;
  scopes: string[];
  expires_in?: string | undefined;
}) {
  return api.post<ClientTokenCreateSchema>("/client-tokens", {
    name,
    scopes,
    expires_in,
  });
}

async function fetchTokens() {
  return api.get<ClientTokenSchema[]>("/client-tokens");
}

async function updateToken(tokenId: number, payload: ClientTokenUpdatePayload) {
  return api.patch<ClientTokenSchema>(`/client-tokens/${tokenId}`, payload);
}

async function deleteToken(tokenId: number) {
  return api.delete(`/client-tokens/${tokenId}`);
}

async function regenerateToken(tokenId: number) {
  return api.put<ClientTokenCreateSchema>(
    `/client-tokens/${tokenId}/regenerate`,
  );
}

async function pairToken(tokenId: number) {
  return api.post<ClientTokenPairSchema>(`/client-tokens/${tokenId}/pair`);
}

async function pollPairStatus(code: string) {
  return api.get(`/client-tokens/pair/${code}/status`);
}

async function exchangeCode(code: string) {
  return api.post<ClientTokenCreateSchema>("/client-tokens/exchange", {
    code,
  });
}

async function fetchAllTokens() {
  return api.get<ClientTokenAdminSchema[]>("/client-tokens/all");
}

async function adminDeleteToken(tokenId: number) {
  return api.delete(`/client-tokens/${tokenId}/admin`);
}

export default {
  createToken,
  fetchTokens,
  updateToken,
  deleteToken,
  regenerateToken,
  pairToken,
  pollPairStatus,
  exchangeCode,
  fetchAllTokens,
  adminDeleteToken,
};
